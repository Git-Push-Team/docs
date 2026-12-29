#!/usr/bin/env python3
"""
scarica_esiti.py -- scarica gli esiti dei test del PoC (tracciamento.json)
dall'ultima esecuzione della CI su main del repository poc.

Lo usano i workflow "Pubblica il sito" (docs) e "Cruscotto" (.github), prima
di tracciamento.py:

    python3 scripts/scarica_esiti.py --repo Git-Push-Team/poc --uscita .tracciamento/tracciamento.json

I token arrivano dalle variabili TOKEN_APP (GitHub App del gruppo, con il
permesso Actions in lettura) e TOKEN_REPO (quello normale della CI): si
provano in quest'ordine, basta che uno riesca a scaricare. Serve il comando
gh, già presente nella CI di GitHub.

In GITHUB_OUTPUT scrive "commit": il commit su cui sono stati eseguiti i test.
Non ferma mai niente: se gli esiti non si possono scaricare lo dice con un
avviso, non scrive il file e termina con 0.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

NOME = "tracciamento"                 # l'artifact caricato dalla CI del poc
FILE = "tracciamento.json"
RAMO = "main"


class NonDisponibile(Exception):
    """Gli esiti non si possono scaricare: il messaggio dice perché."""


def gh(percorso: str, token: str) -> bytes:
    """Una lettura dalle API di GitHub."""
    esito = subprocess.run(["gh", "api", percorso], capture_output=True,
                           env={**os.environ, "GH_TOKEN": token})
    if esito.returncode != 0:
        errore = esito.stderr.decode("utf-8", "replace").strip().splitlines()
        raise NonDisponibile(errore[-1] if errore else "errore di gh")
    return esito.stdout


def scegli(artifacts: list[dict]) -> dict | None:
    """L'artifact dell'esecuzione più recente su main.

    Si guarda anche il repository di partenza: una pull request da un fork
    può avere un branch che si chiama main, e i suoi esiti non sono i nostri."""
    validi = []
    for a in artifacts:
        run = a.get("workflow_run") or {}
        if (not a.get("expired") and run.get("head_branch") == RAMO
                and run.get("head_repository_id") == run.get("repository_id")):
            validi.append(a)
    return max(validi, key=lambda a: (a["workflow_run"].get("id") or 0, a["id"]), default=None)


def scarica(repo: str, token: str) -> dict | None:
    """Gli esiti, oppure None se su main non ce ne sono ancora."""
    elenco = json.loads(gh(f"repos/{repo}/actions/artifacts?name={NOME}&per_page=100", token))
    artifact = scegli(elenco.get("artifacts") or [])
    if artifact is None:
        return None
    contenuto = gh(f"repos/{repo}/actions/artifacts/{artifact['id']}/zip", token)
    with zipfile.ZipFile(io.BytesIO(contenuto)) as archivio:
        dati = json.loads(archivio.read(FILE).decode("utf-8"))
    if not isinstance(dati, dict):
        raise NonDisponibile(f"{FILE} non ha il formato previsto")
    return dati


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scarica gli esiti dei test del PoC.")
    parser.add_argument("--repo", required=True, help="es. Git-Push-Team/poc")
    parser.add_argument("--uscita", required=True, type=Path)
    args = parser.parse_args(argv)

    motivi = []
    for nome in ("TOKEN_APP", "TOKEN_REPO"):
        token = os.environ.get(nome, "")
        if not token:
            motivi.append(f"{nome}: manca")
            continue
        try:
            dati = scarica(args.repo, token)
        except Exception as errore:   # si prova l'altro token
            motivi.append(f"{nome}: {errore}")
            continue
        if dati is None:
            print("::notice title=Requisiti e test::Nessun esito dei test del PoC su main: "
                  "i test compaiono senza esito.")
            return 0
        args.uscita.parent.mkdir(parents=True, exist_ok=True)
        args.uscita.write_text(json.dumps(dati, ensure_ascii=False), encoding="utf-8")
        commit = str(dati.get("commit") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            commit = ""
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                f.write(f"commit={commit}\n")
        print(f"Esiti dei test del PoC scaricati, commit {commit or 'sconosciuto'}.")
        return 0

    print("::warning title=Requisiti e test::Esiti dei test del PoC non scaricati "
          f"({'; '.join(motivi)}). La GitHub App ha il permesso Actions in lettura? "
          "(GUIDA.md del repository docs, sezione 8)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
