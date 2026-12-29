#!/usr/bin/env python3
"""
Prove automatiche di scarica_esiti.py.

    python3 scripts/test_scarica_esiti.py

Non usano la rete: al posto di gh c'è una funzione finta.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scarica_esiti as S  # noqa: E402

COMMIT = "a" * 40


def artifact(id: int, run: int, ramo: str = "main", fork: bool = False, scaduto: bool = False) -> dict:
    return {"id": id, "expired": scaduto,
            "workflow_run": {"id": run, "head_branch": ramo, "repository_id": 1,
                             "head_repository_id": 2 if fork else 1}}


def archivio(dati: object) -> bytes:
    contenuto = io.BytesIO()
    with zipfile.ZipFile(contenuto, "w") as z:
        z.writestr("tracciamento.json", json.dumps(dati))
    return contenuto.getvalue()


class Scelta(unittest.TestCase):
    def test_esecuzione_piu_recente_su_main(self):
        elenco = [artifact(1, 10), artifact(3, 12, "poc/50-prova"), artifact(2, 11)]
        self.assertEqual(S.scegli(elenco)["id"], 2)

    def test_fork_e_scaduti_non_contano(self):
        self.assertIsNone(S.scegli([artifact(1, 10, fork=True), artifact(2, 11, scaduto=True)]))
        self.assertIsNone(S.scegli([{"id": 1, "expired": False, "workflow_run": None}]))


class Scaricamento(unittest.TestCase):
    def setUp(self):
        cartella = tempfile.TemporaryDirectory()
        self.addCleanup(cartella.cleanup)
        self.uscita = Path(cartella.name) / "esiti" / "tracciamento.json"
        self.output = Path(cartella.name) / "output"

    def esegui(self, gh, **token: str) -> str:
        ambiente = {"GITHUB_OUTPUT": str(self.output), "TOKEN_APP": "", "TOKEN_REPO": "", **token}
        testo = io.StringIO()
        with mock.patch.object(S, "gh", gh), mock.patch.dict(os.environ, ambiente), redirect_stdout(testo):
            self.assertEqual(S.main(["--repo", "o/poc", "--uscita", str(self.uscita)]), 0)
        return testo.getvalue()

    @staticmethod
    def risposte(dati: object, vietati: tuple = (), elenco: list | None = None):
        """Un gh finto: i token `vietati` leggono l'elenco ma non scaricano."""
        def gh(percorso: str, token: str) -> bytes:
            if not percorso.endswith("/zip"):
                return json.dumps({"artifacts": [artifact(7, 1)] if elenco is None else elenco}).encode()
            if token in vietati:
                raise S.NonDisponibile("HTTP 403")
            return archivio(dati)
        return gh

    def test_scarica_e_indica_il_commit(self):
        self.esegui(self.risposte({"commit": COMMIT, "test": []}), TOKEN_APP="app")
        self.assertEqual(json.loads(self.uscita.read_text(encoding="utf-8"))["commit"], COMMIT)
        self.assertEqual(self.output.read_text(encoding="utf-8"), f"commit={COMMIT}\n")

    def test_se_un_token_non_scarica_si_prova_l_altro(self):
        self.esegui(self.risposte({"commit": COMMIT, "test": []}, vietati=("app",)),
                    TOKEN_APP="app", TOKEN_REPO="repo")
        self.assertTrue(self.uscita.exists())

    def test_nessun_token_riesce(self):
        testo = self.esegui(self.risposte({}, vietati=("app", "repo")), TOKEN_APP="app", TOKEN_REPO="repo")
        self.assertIn("::warning", testo)
        self.assertIn("HTTP 403", testo)
        self.assertFalse(self.uscita.exists())

    def test_nessun_esito_su_main(self):
        testo = self.esegui(self.risposte({}, elenco=[]), TOKEN_REPO="repo")
        self.assertIn("::notice", testo)
        self.assertFalse(self.uscita.exists())

    def test_un_commit_strano_non_arriva_ai_passi_successivi(self):
        self.esegui(self.risposte({"commit": "x\naltro=1", "test": []}), TOKEN_REPO="repo")
        self.assertEqual(self.output.read_text(encoding="utf-8"), "commit=\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
