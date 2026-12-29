#!/usr/bin/env python3
"""
tracciamento.py -- pagina "Requisiti e test" del sito (site/tracciamento.html).

Incrocia tre cose:
  1. i requisiti dell'Analisi dei Requisiti: codice, descrizione, priorità e
     modo di verifica (T, A, I, D), letti dal sorgente LaTeX;
  2. i test del PoC che citano un requisito, nel nome del test
     (test "... (RF-15)") oppure in un commento subito sopra (# RF-15);
  3. se ci sono, gli esiti dell'ultima esecuzione dei test nella CI del PoC
     (tracciamento.json, scritto da concierge/test/support/tracciamento.rb).

Uso, dalla cartella principale del repository docs:

    python3 scripts/tracciamento.py --poc ../poc
    python3 scripts/tracciamento.py --poc ../poc --risultati tracciamento.json
    python3 scripts/tracciamento.py --poc ../poc --privato ../.github-private

Con --privato scrive anche, come il cruscotto, nel repository .github-private:
tracciamento/README.md (tabelle Markdown), tabelle/tracciamento-*.tex (nel Piano
di Qualifica va solo il riepilogo), dati/tracciamento.csv e una riga di riepilogo nel
cruscotto (README.md e profile/README.md).

Senza --risultati la pagina mostra i test trovati nel codice con "esito non
disponibile". Lo script non ferma mai niente: se manca qualcosa la pagina
lo dice, la CI mostra un avviso e lo script termina comunque con 0
(con --rigoroso termina con 1 se un test cita un codice che non esiste).

Un codice nel nome di un test dice che il test riguarda quel requisito, non
che lo verifichi tutto: la corrispondenza la controlla il Verificatore.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MILESTONE = ("PB", "RTB")            # si usa l'AdR della milestone più avanzata
ADR = Path("documenti/esterni/analisi-dei-requisiti.tex")
MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
        "agosto", "settembre", "ottobre", "novembre", "dicembre"]

# RF-15, RQ-06, RP-2, RV-012: tipo + numero. Non deve essere attaccato a
# lettere o cifre (così "test_rf_15" o "XRF-1" non contano), ma può seguire
# "_" o "(" perché Rails trasforma gli spazi del nome del test in "_".
CODICE = re.compile(r"(?<![A-Za-z0-9])R([FQPV])-0*(\d{1,3})(?!\d)")
TEST_BLOCCO = re.compile(r"""^\s*test\s*\(?\s*(["'])((?:\\.|(?!\1).)*)\1""")
TEST_METODO = re.compile(r"^\s*def\s+(test_\w+[?!]?)")

PRIORITA = ("Obbligatorio", "Desiderabile", "Facoltativo")
VERIFICA = {"T": "test", "A": "analisi", "I": "ispezione", "D": "dimostrazione"}
TIPI = {"F": "funzionali", "Q": "di qualità", "P": "prestazionali", "V": "di vincolo"}

# stato di un requisito: (etichetta, ordine nei filtri)
STATI = {
    "fallito":      "Test non superati",
    "superato":     "Test superati",
    "parziale":     "Parziale",
    "saltato":      "Solo test saltati",
    "da-eseguire":  "Esito non disponibile",
    "non-eseguito": "Test non eseguiti",
    "nessun-test":  "Nessun test",
    "non-previsto": "Verifica senza test",
}
ESITI = {
    "superato": "superato", "fallito": "fallito", "errore": "errore",
    "saltato": "saltato", "non-eseguito": "non eseguito", None: "esito non disponibile",
}

e = html.escape


# --------------------------------------------------------------------------
#  Dati
# --------------------------------------------------------------------------
@dataclass
class Requisito:
    codice: str
    descrizione: str
    priorita: str
    verifica: str
    prove: list = field(default_factory=list)
    stato: str = ""


@dataclass
class Prova:
    """Un test: definito nel codice, eseguito in CI, o entrambe le cose."""
    file: str
    riga: int
    nome: str
    codici: list
    classe: str = ""
    esito: str | None = None          # None: esito non disponibile
    messaggio: str = ""


def normalizza(tipo: str, numero: str) -> str:
    """('F', '6') -> 'RF-06': lo stesso formato dei codici dell'AdR."""
    return f"R{tipo}-{int(numero):02d}"


def trova_codici(testo: str) -> list[str]:
    visti: list[str] = []
    for m in CODICE.finditer(testo):
        codice = normalizza(m.group(1), m.group(2))
        if codice not in visti:
            visti.append(codice)
    return visti


def latex_in_testo(s: str) -> str:
    """Il poco LaTeX delle tabelle dei requisiti in testo semplice."""
    s = re.sub(r"(?<!\\)%.*", "", s)
    s = s.replace("\\&", "&").replace("\\%", "%").replace("\\_", "_").replace("\\#", "#")
    s = s.replace("---", "—").replace("--", "–").replace("~", " ")
    s = s.replace("``", "“").replace("''", "”")
    precedente = None
    while precedente != s:            # comandi con argomento, anche annidati
        precedente = s
        s = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\[a-zA-Z]+\*?", " ", s)
    s = s.replace("{", "").replace("}", "").replace("\\", "")
    return re.sub(r"\s+", " ", s).strip()


def trova_adr(docs: Path) -> Path | None:
    for milestone in MILESTONE:
        percorso = docs / milestone / ADR
        if percorso.exists():
            return percorso
    return None


def versione_adr(adr: Path) -> str:
    """La versione più recente, dal registro delle modifiche."""
    registro = adr.with_name(adr.stem + ".registro.tex")
    if registro.exists():
        m = re.search(r"^\\modifica\{([^}]*)\}", registro.read_text(encoding="utf-8"), re.M)
        if m:
            return m.group(1)
    return ""


def leggi_requisiti(adr: Path) -> list[Requisito]:
    """Le righe delle tabelle dei requisiti:
    \\hypertarget{req:RF-01}{...} & descrizione & Obbligatorio & T & fonti \\\\"""
    requisiti: list[Requisito] = []
    riga_in_corso = ""
    for riga in adr.read_text(encoding="utf-8").splitlines():
        if not riga_in_corso and "\\hypertarget{req:" not in riga:
            continue
        riga_in_corso += " " + riga.strip()
        if not riga_in_corso.rstrip().endswith("\\\\"):
            continue                  # la riga della tabella continua sotto
        testo, riga_in_corso = riga_in_corso.strip()[:-2], ""
        m = re.search(r"\\hypertarget\{req:([^}]*)\}", testo)
        celle = [c.strip() for c in re.split(r"(?<!\\)&", testo)]
        if not m or len(celle) < 4:
            continue
        codici = trova_codici(m.group(1))
        if not codici:
            continue
        priorita = latex_in_testo(celle[2]).capitalize()
        requisiti.append(Requisito(
            codice=codici[0],
            descrizione=latex_in_testo(celle[1]),
            priorita=priorita if priorita in PRIORITA else (priorita or "?"),
            verifica=latex_in_testo(celle[3]).upper(),
        ))
    return requisiti


def file_di_test(poc: Path) -> list[Path]:
    esclusi = {"vendor", "node_modules", ".git", "tmp"}
    return sorted(p for p in poc.glob("**/test/**/*.rb")
                  if not esclusi.intersection(p.relative_to(poc).parts))


def codici_nei_commenti(righe: list[str], indice: int) -> list[str]:
    """I codici nei commenti subito sopra la riga del test (# RF-15)."""
    inizio = indice
    while inizio > 0 and righe[inizio - 1].strip().startswith("#"):
        inizio -= 1
    return trova_codici("\n".join(righe[inizio:indice]))


def leggi_test(poc: Path) -> list[Prova]:
    """I test definiti nel codice: test "..." do  oppure  def test_..."""
    prove: list[Prova] = []
    for percorso in file_di_test(poc):
        try:
            righe = percorso.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        relativo = percorso.relative_to(poc).as_posix()
        for i, riga in enumerate(righe):
            m = TEST_BLOCCO.match(riga)
            nome = m.group(2) if m else None
            if nome is None:
                m = TEST_METODO.match(riga)
                nome = nome_leggibile(m.group(1)) if m else None
            if nome is None:
                continue
            codici = trova_codici(nome)
            codici += [c for c in codici_nei_commenti(righe, i) if c not in codici]
            prove.append(Prova(file=relativo, riga=i + 1, nome=nome, codici=codici))
    return prove


def nome_leggibile(nome_metodo: str) -> str:
    """'test_una_chiamata_(RF-15)' -> 'una chiamata (RF-15)'."""
    nome = re.sub(r"^test_", "", nome_metodo)
    return nome.replace("_", " ").strip()


def leggi_risultati(percorso: Path | None) -> tuple[dict | None, str]:
    """(dati, motivo): dati è None se il file manca o non si legge."""
    if percorso is None:
        return None, "nessun file di esiti indicato"
    if not percorso.exists():
        return None, f"il file {percorso.name} non c'è"
    try:
        dati = json.loads(percorso.read_text(encoding="utf-8"))
    except (OSError, ValueError) as errore:
        return None, f"il file {percorso.name} non si legge ({errore})"
    if not isinstance(dati, dict) or not isinstance(dati.get("test"), list):
        return None, f"il file {percorso.name} non ha l'elenco dei test"
    return dati, ""


def incrocia(statiche: list[Prova], risultati: dict | None) -> list[Prova]:
    """Unisce i test del codice con quelli eseguiti, per file e riga.

    Un test eseguito prende i codici dalla sua definizione nel codice (nome e
    commenti sopra) e dal nome con cui è stato eseguito. Un test del codice
    che non risulta eseguito resta, con esito "non-eseguito"."""
    if risultati is None:
        return statiche
    per_posizione = {(p.file, p.riga): p for p in statiche}
    usate: set[tuple[str, int]] = set()
    prove: list[Prova] = []
    for r in risultati["test"]:
        if not isinstance(r, dict):
            continue
        chiave = (str(r.get("file", "")), int(r.get("riga") or 0))
        definizione = per_posizione.get(chiave)
        nome_eseguito = nome_leggibile(str(r.get("nome", "")))
        codici = list(definizione.codici) if definizione else []
        codici += [c for c in trova_codici(str(r.get("nome", ""))) if c not in codici]
        if definizione:
            usate.add(chiave)
        nome = definizione.nome if definizione and "#{" not in definizione.nome else nome_eseguito
        esito = r.get("esito")
        prove.append(Prova(file=chiave[0], riga=chiave[1], nome=nome, codici=codici,
                           classe=str(r.get("classe") or ""),
                           esito=esito if esito in ESITI else "errore",
                           messaggio=str(r.get("messaggio") or "")))
    for p in statiche:
        if (p.file, p.riga) not in usate:
            prove.append(Prova(file=p.file, riga=p.riga, nome=p.nome, codici=p.codici,
                               esito="non-eseguito"))
    return prove


def stato(requisito: Requisito) -> str:
    if not requisito.prove:
        return "nessun-test" if "T" in requisito.verifica else "non-previsto"
    esiti = {p.esito for p in requisito.prove}
    if esiti & {"fallito", "errore"}:
        return "fallito"
    if esiti == {"superato"}:
        return "superato"
    if "superato" in esiti:           # gli altri sono saltati o non eseguiti
        return "parziale"
    if None in esiti:
        return "da-eseguire"
    if "saltato" in esiti:
        return "saltato"
    return "non-eseguito"


@dataclass
class Tracciamento:
    requisiti: list[Requisito]
    prove: list[Prova]
    sconosciuti: dict             # codice -> [Prova]
    senza_codice: list[Prova]
    ha_esiti: bool
    avvisi: list[str]
    fonte_adr: str = ""
    versione_adr: str = ""
    risultati: dict | None = None
    repo_poc: str = ""
    commit_poc: str = ""


def costruisci(docs: Path, poc: Path | None, file_risultati: Path | None,
               adr: Path | None = None, repo_poc: str = "") -> Tracciamento:
    avvisi: list[str] = []
    adr = adr or trova_adr(docs)
    requisiti: list[Requisito] = []
    if adr and adr.exists():
        requisiti = leggi_requisiti(adr)
        if not requisiti:
            avvisi.append(f"Nessun requisito trovato in {adr.name}: è cambiato il formato delle tabelle?")
    else:
        avvisi.append("Analisi dei Requisiti non trovata: la pagina mostra solo i test.")

    statiche: list[Prova] = []
    if poc and poc.exists():
        statiche = leggi_test(poc)
        if not statiche:
            avvisi.append("Nessun test trovato nel codice del PoC.")
    else:
        avvisi.append("Codice del PoC non disponibile: i test si vedono solo dagli esiti.")

    risultati, motivo = leggi_risultati(file_risultati)
    if risultati is None:
        avvisi.append(f"Esiti dei test non disponibili ({motivo}): la pagina mostra i test "
                      "trovati nel codice, senza dire se passano.")
    prove = incrocia(statiche, risultati)

    per_codice = {r.codice: r for r in requisiti}
    sconosciuti: dict[str, list[Prova]] = {}
    for p in prove:
        for c in p.codici:
            if c in per_codice:
                per_codice[c].prove.append(p)
            elif requisiti:
                sconosciuti.setdefault(c, []).append(p)
    for r in requisiti:
        r.stato = stato(r)
    if any(p.esito == "non-eseguito" for p in prove):
        avvisi.append("Alcuni test del codice non risultano eseguiti: o non sono stati lanciati, "
                      "o il codice è cambiato dopo l'esecuzione (righe spostate).")

    commit = str((risultati or {}).get("commit") or "")
    if not commit and poc and poc.exists():
        esito = subprocess.run(["git", "-C", str(poc), "rev-parse", "HEAD"],
                               capture_output=True, text=True)
        commit = esito.stdout.strip() if esito.returncode == 0 else ""
    return Tracciamento(
        requisiti=requisiti, prove=prove, sconosciuti=sconosciuti,
        senza_codice=[p for p in prove if not p.codici], ha_esiti=risultati is not None,
        avvisi=avvisi, fonte_adr=adr.relative_to(docs).as_posix() if adr and adr.is_relative_to(docs) else "",
        versione_adr=versione_adr(adr) if adr and adr.exists() else "",
        risultati=risultati, repo_poc=repo_poc or str((risultati or {}).get("repository") or ""),
        commit_poc=commit,
    )


def numeri(t: Tracciamento) -> dict:
    obbligatori = [r for r in t.requisiti if r.priorita == "Obbligatorio"]
    da_testare = [r for r in obbligatori if "T" in r.verifica]
    return {
        "requisiti": len(t.requisiti),
        "obbligatori": len(obbligatori),
        "obbligatori_T": len(da_testare),
        "obbligatori_T_superati": sum(r.stato == "superato" for r in da_testare),
        "obbligatori_T_parziali": sum(r.stato == "parziale" for r in da_testare),
        "obbligatori_T_con_test": sum(bool(r.prove) for r in da_testare),
        "requisiti_con_test": sum(bool(r.prove) for r in t.requisiti),
        "requisiti_falliti": sum(r.stato == "fallito" for r in t.requisiti),
        "test": len(t.prove),
        "test_con_codice": sum(bool(p.codici) for p in t.prove),
        "test_superati": sum(p.esito == "superato" for p in t.prove),
        "test_falliti": sum(p.esito in ("fallito", "errore") for p in t.prove),
        "test_saltati": sum(p.esito == "saltato" for p in t.prove),
        "codici_sconosciuti": len(t.sconosciuti),
    }


# --------------------------------------------------------------------------
#  Pagina
# --------------------------------------------------------------------------
def percentuale(parte: int, totale: int) -> str:
    return f"{round(100 * parte / totale)}%" if totale else "–"


def test_success_rate(n: dict) -> str:
    """MPC-TSR del Piano di Qualifica: test superati sul totale degli eseguiti
    (i saltati non sono stati eseguiti). Troncata, non arrotondata: con anche
    un solo test fallito non deve comparire 100%."""
    eseguiti = n["test_superati"] + n["test_falliti"]
    if not eseguiti:
        return "–"
    intero, decimale = divmod(1000 * n["test_superati"] // eseguiti, 10)
    return f"{intero},{decimale}%" if decimale else f"{intero}%"


def parziali(n: dict) -> str:
    """', più 3 parziali' oppure niente."""
    quanti = n["obbligatori_T_parziali"]
    return f", più {quanti} " + ("parziale" if quanti == 1 else "parziali") if quanti else ""


def data_leggibile(iso: str) -> str:
    try:
        quando = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso
    try:
        from zoneinfo import ZoneInfo
        quando = quando.astimezone(ZoneInfo("Europe/Rome"))
        zona = ""
    except Exception:                 # niente fusi orari installati: si resta in UTC
        quando = quando.astimezone(timezone.utc)
        zona = " UTC"
    return f"{quando.day} {MESI[quando.month - 1]} {quando.year}, {quando:%H:%M}{zona}"


def url_file(t: Tracciamento, p: Prova) -> str:
    if not t.repo_poc:
        return ""
    return f"https://github.com/{t.repo_poc}/blob/{t.commit_poc or 'main'}/{p.file}#L{p.riga}"


def voce_prova(t: Tracciamento, p: Prova, con_codici: bool = False) -> str:
    esito = p.esito if p.esito else "nd"
    url = url_file(t, p)
    posizione = f"{p.file}:{p.riga}"
    posizione = (f'<a href="{e(url)}" target="_blank" rel="noopener">{e(posizione)}</a>'
                 if url else e(posizione))
    classe = f'<span class="classe">{e(p.classe)}</span> · ' if p.classe else ""
    codici = ""
    if con_codici and p.codici:
        codici = " " + " ".join(f'<code>{e(c)}</code>' for c in p.codici)
    messaggio = (f'<div class="messaggio m-{e(esito)}">{e(p.messaggio)}</div>'
                 if p.messaggio else "")
    return (f'<li class="prova"><span class="esito e-{e(esito)}">{e(ESITI.get(p.esito, p.esito or ""))}</span>'
            f'<div><div class="nome-test">{e(p.nome)}{codici}</div>'
            f'<div class="dove">{classe}{posizione}</div>{messaggio}</div></li>')


def riga_requisito(t: Tracciamento, r: Requisito) -> str:
    prove = "".join(voce_prova(t, p) for p in sorted(r.prove, key=lambda p: (p.esito or "", p.file, p.riga)))
    dettaglio = (f'<details><summary>{len(r.prove)} test</summary><ul class="prove">{prove}</ul></details>'
                 if r.prove else '<span class="tenue">nessuno</span>')
    verifica = ", ".join(VERIFICA.get(v.strip(), v.strip()) for v in r.verifica.split(",") if v.strip())
    cerca = e(f"{r.codice} {r.descrizione} {r.priorita} {' '.join(p.nome for p in r.prove)}".lower(), quote=True)
    return (f'<tr data-stato="{r.stato}" data-priorita="{e(r.priorita.lower())}" data-cerca="{cerca}">'
            f'<td class="codice">{e(r.codice)}</td>'
            f'<td>{e(r.descrizione)}</td>'
            f'<td>{e(r.priorita)}</td>'
            f'<td title="{e(verifica)}">{e(r.verifica)}</td>'
            f'<td><span class="stato s-{r.stato}">{e(STATI[r.stato])}</span></td>'
            f'<td>{dettaglio}</td></tr>')


def scheda(titolo: str, valore: str, nota: str, tono: str = "") -> str:
    return (f'<div class="scheda {tono}"><div class="valore">{e(valore)}</div>'
            f'<div class="titolo">{e(titolo)}</div><div class="nota">{e(nota)}</div></div>')


def pagina(t: Tracciamento, nome_gruppo: str = "Git Push Team") -> str:
    n = numeri(t)
    adesso = datetime.now(timezone.utc).isoformat()

    fonti = []
    if t.fonte_adr:
        fonti.append(f"Requisiti: <strong>Analisi dei Requisiti</strong>"
                     f"{' v' + e(t.versione_adr) if t.versione_adr else ''} ({e(t.fonte_adr)}).")
    if t.ha_esiti and t.risultati:
        quando = data_leggibile(str(t.risultati.get("generato") or ""))
        run = str(t.risultati.get("esecuzione") or "")
        commit = t.commit_poc[:7] if t.commit_poc else "?"
        legame = f' · <a href="{e(run)}" target="_blank" rel="noopener">esecuzione della CI</a>' if run else ""
        fonti.append(f"Esiti: test del PoC eseguiti il {e(quando)} sul commit <code>{e(commit)}</code>{legame}.")
    elif t.prove:
        fonti.append("Esiti: non disponibili. I test sono letti dal codice del PoC"
                     f"{' (commit <code>' + e(t.commit_poc[:7]) + '</code>)' if t.commit_poc else ''}.")
    fonti.append(f"Pagina generata il {e(data_leggibile(adesso))}.")

    avvisi = "".join(f"<li>{e(a)}</li>" for a in t.avvisi)
    avvisi = f'<div class="avviso"><strong>Da sapere</strong><ul>{avvisi}</ul></div>' if avvisi else ""

    schede = [
        scheda("Obbligatori da testare con i test superati" if t.ha_esiti
               else "Obbligatori da testare con almeno un test",
               f"{n['obbligatori_T_superati']}/{n['obbligatori_T']}" if t.ha_esiti
               else f"{n['obbligatori_T_con_test']}/{n['obbligatori_T']}",
               (f"{percentuale(n['obbligatori_T_superati'], n['obbligatori_T'])} dei requisiti "
                f"obbligatori con verifica T{parziali(n)}" if t.ha_esiti else
                "nel codice del PoC (esiti non disponibili)"), "blu"),
        scheda("Test superati (MPC-TSR)", test_success_rate(n),
               f"{n['test_superati']} superati su {n['test_superati'] + n['test_falliti']} eseguiti"
               if t.ha_esiti else "esiti non disponibili",
               "rosso" if n["test_falliti"] else ""),
        scheda("Requisiti con test non superati", str(n["requisiti_falliti"]),
               f"{n['test_falliti']} test falliti o in errore, {n['test_saltati']} saltati",
               "rosso" if n["requisiti_falliti"] else ""),
        scheda("Codici che non esistono nell'AdR", str(n["codici_sconosciuti"]),
               "citati nei test: refuso o requisito tolto", "ambra" if n["codici_sconosciuti"] else ""),
        scheda("Test che citano un requisito", f"{n['test_con_codice']}/{n['test']}",
               f"{n['test'] - n['test_con_codice']} test senza codice", ""),
    ]

    conteggi = {s: sum(r.stato == s for r in t.requisiti) for s in STATI}
    filtri_stato = "".join(
        f'<button type="button" data-filtro="stato" data-valore="{s}" aria-pressed="false">'
        f'<span class="pallino s-{s}"></span>{e(etichetta)} <span class="conta">{conteggi[s]}</span></button>'
        for s, etichetta in STATI.items() if conteggi[s])
    filtri_priorita = "".join(
        f'<button type="button" data-filtro="priorita" data-valore="{p.lower()}" aria-pressed="false">{p} '
        f'<span class="conta">{sum(r.priorita == p for r in t.requisiti)}</span></button>'
        for p in PRIORITA if any(r.priorita == p for r in t.requisiti))

    righe = "".join(riga_requisito(t, r) for r in t.requisiti)
    tabella = (f"""
<section id="requisiti">
  <h2>Requisiti</h2>
  <div class="filtri" role="group" aria-label="Filtra per stato">{filtri_stato}</div>
  <div class="filtri" role="group" aria-label="Filtra per priorità">{filtri_priorita}
    <label class="cerca"><span class="nascosto">Cerca</span>
      <input id="cerca" type="search" placeholder="Cerca codice, testo o test" autocomplete="off"></label>
  </div>
  <p class="contatore" id="contatore" aria-live="polite"></p>
  <div class="contenitore-tabella"><table>
    <thead><tr><th>Codice</th><th>Descrizione</th><th>Priorità</th><th title="Verifica: T test, A analisi, I ispezione, D dimostrazione">Ver.</th><th>Stato</th><th>Test</th></tr></thead>
    <tbody>{righe}</tbody>
  </table></div>
</section>""" if t.requisiti else "")

    sconosciuti = ""
    if t.sconosciuti:
        voci = "".join(
            f'<li><code>{e(c)}</code><ul class="prove">{"".join(voce_prova(t, p) for p in ps)}</ul></li>'
            for c, ps in sorted(t.sconosciuti.items()))
        sconosciuti = (f'<section id="sconosciuti"><h2>Codici citati nei test ma assenti nell\'AdR</h2>'
                       f'<p class="tenue">Un refuso nel test o un requisito rinumerato o tolto: '
                       f'va corretto il test o l\'Analisi dei Requisiti.</p><ul class="elenco">{voci}</ul></section>')

    senza = ""
    if t.senza_codice:
        voci = "".join(voce_prova(t, p) for p in sorted(t.senza_codice, key=lambda p: (p.file, p.riga)))
        senza = (f'<section id="senza-codice"><h2>Test senza codice di requisito</h2>'
                 f'<details><summary>{len(t.senza_codice)} test</summary>'
                 f'<p class="tenue">Non tutti devono averne uno (strumenti di prova, infrastruttura), '
                 f'ma quelli che controllano un comportamento richiesto dovrebbero citarlo.</p>'
                 f'<ul class="prove">{voci}</ul></details></section>')

    menu = '<a href="index.html">Documenti</a>' + "".join(
        f'<a href="#{ancora}">{testo}</a>' for ancora, testo, presente in (
            ("requisiti", "Requisiti", tabella), ("sconosciuti", "Codici assenti", sconosciuti),
            ("senza-codice", "Test senza codice", senza)) if presente)
    return MODELLO.format(
        menu=menu, nome=e(nome_gruppo), css=CSS, js=JS, fonti="<br>".join(fonti), avvisi=avvisi,
        schede="".join(schede), tabella=tabella, sconosciuti=sconosciuti, senza=senza)


def riepilogo_markdown(t: Tracciamento) -> str:
    n = numeri(t)
    righe = ["## Requisiti e test", ""]
    if t.ha_esiti:
        righe.append(f"- Obbligatori con verifica T e test superati: "
                     f"**{n['obbligatori_T_superati']}/{n['obbligatori_T']}** "
                     f"({percentuale(n['obbligatori_T_superati'], n['obbligatori_T'])}){parziali(n)}")
        righe.append(f"- Test superati sul totale degli eseguiti (MPC-TSR): **{test_success_rate(n)}**")
    righe += [
        f"- Obbligatori con verifica T e almeno un test nel codice: "
        f"{n['obbligatori_T_con_test']}/{n['obbligatori_T']}",
        f"- Requisiti con test non superati: {n['requisiti_falliti']}",
        f"- Test che citano un requisito: {n['test_con_codice']}/{n['test']}",
        f"- Codici citati ma assenti nell'AdR: {n['codici_sconosciuti']}",
    ]
    falliti = [r for r in t.requisiti if r.stato == "fallito"]
    if falliti:
        righe += ["", "**Requisiti con test non superati:** " + ", ".join(r.codice for r in falliti)]
    if t.sconosciuti:
        righe += ["", "**Codici assenti nell'AdR:** " + ", ".join(
            f"`{c}` ({', '.join(f'{p.file}:{p.riga}' for p in ps)})" for c, ps in sorted(t.sconosciuti.items()))]
    if t.avvisi:
        righe += ["", *[f"> {a}" for a in t.avvisi]]
    righe += ["", "_Un codice nel nome di un test dice che il test riguarda il requisito, "
              "non che lo verifichi tutto: la corrispondenza la controlla il Verificatore._", ""]
    return "\n".join(righe)


def annota(t: Tracciamento) -> None:
    """Avvisi nella CI di GitHub: non fanno fallire niente."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    nello_stesso_repo = t.repo_poc and os.environ.get("GITHUB_REPOSITORY") == t.repo_poc
    for codice, prove in sorted(t.sconosciuti.items()):
        for p in prove:
            dove = f" file={p.file},line={p.riga}," if nello_stesso_repo else " "
            print(f"::warning{dove}title=Requisito inesistente::{p.file}:{p.riga} cita {codice}, "
                  "che non è nell'Analisi dei Requisiti")
    for a in t.avvisi:
        print(f"::notice title=Requisiti e test::{a}")


# --------------------------------------------------------------------------
#  Repository privato (.github-private), come il cruscotto
# --------------------------------------------------------------------------
#  tracciamento/README.md          pagina Markdown con tabelle (solo membri)
#  tabelle/tracciamento-*.tex      tabelle LaTeX (nel Piano di Qualifica solo il riepilogo)
#  dati/tracciamento.csv           una riga per coppia requisito-test
#  README.md, profile/README.md,   una riga di riepilogo con il collegamento,
#  tabelle/README.md               tra due marcatori (si sostituisce, non si accoda)
MARCATORE = "tracciamento"
ICONE = {
    "superato": "🟢", "parziale": "🟣", "fallito": "🔴", "saltato": "🟠", "da-eseguire": "🔵",
    "non-eseguito": "🔵", "nessun-test": "🟡", "non-previsto": "⚪",
}
ICONE_ESITO = {"superato": "🟢", "fallito": "🔴", "errore": "🔴", "saltato": "🟠",
               "non-eseguito": "🔵", None: "🔵"}


def identificativi(t: Tracciamento) -> dict[int, str]:
    """TP-001, TP-002...: un numero per test, in ordine di file e riga.
    Valgono per un'estrazione: se si aggiungono test, la numerazione cambia."""
    ordinati = sorted(t.prove, key=lambda p: (p.file, p.riga, p.classe, p.nome))
    return {id(p): f"TP-{i:03d}" for i, p in enumerate(ordinati, 1)}


def tex(testo: str, massimo: int = 0) -> str:
    """Testo libero sicuro dentro LaTeX, accorciato se serve."""
    testo = " ".join(str(testo).split())
    if massimo and len(testo) > massimo:
        testo = testo[:massimo - 1].rstrip() + "…"
    # una sola passata: le graffe di \textbackslash{} non vanno protette a loro volta
    return testo.translate(str.maketrans({
        "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
        "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}))


def md(testo: str) -> str:
    """Testo dentro una cella di tabella Markdown."""
    return " ".join(str(testo).split()).replace("|", "\\|")


def oggi_iso() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def intestazione_tex(t: Tracciamento, uso: str) -> str:
    fonte = f"esiti del commit {t.commit_poc[:7]} del PoC" if t.ha_esiti else "esiti non disponibili"
    return (f"% Generato da scripts/tracciamento.py (repository docs) il {oggi_iso()}:\n"
            f"% Analisi dei Requisiti {('v' + t.versione_adr) if t.versione_adr else ''}, {fonte}.\n"
            "% Non modificatelo a mano: si rigenera dall'AdR e dai test del PoC.\n"
            f"% {uso}\n")


def esito_tex(p: Prova) -> str:
    return ESITI.get(p.esito, str(p.esito))


def tabelle_latex_tracciamento(t: Tracciamento) -> dict[str, str]:
    """Nome del file -> contenuto. Usano \\intestazione{} della classe gpt.cls."""
    consultazione = intestazione_tex(t, "Solo per consultazione, non per il Piano di Qualifica: "
                                        "gli ID TP-nnn cambiano quando si aggiungono test.")
    ids = identificativi(t)
    file: dict[str, str] = {}
    quando = f"al {oggi_iso()}" + ("" if t.ha_esiti else ", esiti non disponibili")

    # 1. riepilogo per priorità
    righe = [r"\begin{table}[H]", r"  \centering", r"  \small",
             rf"  \caption{{Requisiti con verifica T e test automatici del PoC, per priorità ({quando})"
             r"\label{tab:tracciamento-riepilogo}}",
             r"  \begin{tabular}{@{}lrrrrrr@{}}", r"    \toprule",
             r"    \intestazione{Priorità} & \intestazione{Requisiti} & \intestazione{Verifica T} & "
             r"\intestazione{Con test} & \intestazione{Superati} & \intestazione{Parziali} & "
             r"\intestazione{Copertura} \\",
             r"    \midrule"]

    def riga_riepilogo(etichetta: str, valori: list[int]) -> str:
        # copertura: requisiti con tutti i test superati (senza esiti: con un
        # test nel codice) su quelli con verifica T; i parziali non contano
        copertura = percentuale(valori[3] if t.ha_esiti else valori[2], valori[1]).replace("%", r"\,\%")
        esiti = [str(v) if t.ha_esiti else "--" for v in valori[3:]]
        return " & ".join([f"    {etichetta}", *(str(v) for v in valori[:3]), *esiti, copertura]) + r" \\"

    totali = [0, 0, 0, 0, 0]
    for priorita in PRIORITA:
        gruppo = [r for r in t.requisiti if r.priorita == priorita]
        if not gruppo:
            continue
        da_testare = [r for r in gruppo if "T" in r.verifica]
        valori = [len(gruppo), len(da_testare), sum(bool(r.prove) for r in da_testare),
                  sum(r.stato == "superato" for r in da_testare),
                  sum(r.stato == "parziale" for r in da_testare)]
        totali = [a + b for a, b in zip(totali, valori)]
        righe.append(riga_riepilogo(priorita, valori))
    righe += [r"    \midrule", riga_riepilogo(r"\textbf{Totale}", totali),
              r"    \bottomrule", r"  \end{tabular}", r"\end{table}"]
    file["tracciamento-riepilogo.tex"] = (intestazione_tex(t, "Per il Piano di Qualifica.")
                                          + "\n".join(righe) + "\n")

    # 2. requisito -> test
    righe = [r"\begingroup\small", r"\begin{longtable}{@{}p{1.6cm}p{2.3cm}p{1cm}"
             r">{\raggedright\arraybackslash}p{\dimexpr\linewidth-1.6cm-2.3cm-1cm-3.4cm-8\tabcolsep\relax}"
             r">{\raggedright\arraybackslash}p{3.4cm}@{}}",
             rf"  \caption{{Tracciamento requisiti $\rightarrow$ test automatici del PoC ({quando})"
             r"\label{tab:tracciamento-requisiti}}\\",
             r"  \toprule",
             r"  \intestazione{Requisito} & \intestazione{Priorità} & \intestazione{Ver.} & "
             r"\intestazione{Test} & \intestazione{Stato} \\",
             r"  \midrule\endfirsthead",
             r"  \toprule",
             r"  \intestazione{Requisito} & \intestazione{Priorità} & \intestazione{Ver.} & "
             r"\intestazione{Test} & \intestazione{Stato} \\",
             r"  \midrule\endhead",
             r"  \bottomrule\endfoot"]
    for r in t.requisiti:
        test = ", ".join(sorted(ids[id(p)] for p in r.prove)) or "--"
        righe.append(f"  {tex(r.codice)} & {tex(r.priorita)} & {tex(r.verifica)} & {test} & "
                     f"{tex(STATI[r.stato])} " + r"\\")
    righe += [r"\end{longtable}", r"\endgroup"]
    file["tracciamento-requisiti.tex"] = consultazione + "\n".join(righe) + "\n"

    # 3. test -> requisiti
    righe = [r"\begingroup\small", r"\begin{longtable}{@{}p{1.3cm}"
             r">{\raggedright\arraybackslash}p{\dimexpr\linewidth-1.3cm-3.6cm-2.4cm-2cm-8\tabcolsep\relax}"
             r">{\raggedright\arraybackslash}p{3.6cm}>{\raggedright\arraybackslash}p{2.4cm}p{2cm}@{}}",
             rf"  \caption{{Test automatici del PoC e requisiti che citano ({quando})"
             r"\label{tab:tracciamento-test}}\\",
             r"  \toprule",
             r"  \intestazione{ID} & \intestazione{Test} & \intestazione{File} & "
             r"\intestazione{Requisiti} & \intestazione{Esito} \\",
             r"  \midrule\endfirsthead",
             r"  \toprule",
             r"  \intestazione{ID} & \intestazione{Test} & \intestazione{File} & "
             r"\intestazione{Requisiti} & \intestazione{Esito} \\",
             r"  \midrule\endhead",
             r"  \bottomrule\endfoot"]
    for p in sorted(t.prove, key=lambda p: ids[id(p)]):
        nome_file = tex(p.file.rsplit("/test/", 1)[-1])
        nome_file = nome_file.replace("/", r"/\allowbreak{}").replace(r"\_", r"\_\allowbreak{}")
        righe.append(f"  {ids[id(p)]} & {tex(p.nome, 90)} & \\texttt{{{nome_file}:{p.riga}}} & "
                     f"{tex(', '.join(p.codici)) or '--'} & {tex(esito_tex(p))} " + r"\\")
    righe += [r"\end{longtable}", r"\endgroup"]
    file["tracciamento-test.tex"] = consultazione + "\n".join(righe) + "\n"
    return file


def url_privato(org: str, percorso: str) -> str:
    return f"https://github.com/{org}/.github-private/blob/HEAD/{percorso}"


def markdown_privato(t: Tracciamento, org: str) -> str:
    n = numeri(t)
    ids = identificativi(t)

    def collegamento(p: Prova) -> str:
        url = url_file(t, p)
        testo = f"{p.file.rsplit('/test/', 1)[-1]}:{p.riga}"
        return f"[{testo}]({url})" if url else f"`{testo}`"

    fonti = []
    if t.versione_adr:
        fonti.append(f"Analisi dei Requisiti v{t.versione_adr}")
    if t.ha_esiti and t.risultati:
        run = str(t.risultati.get("esecuzione") or "")
        quando = data_leggibile(str(t.risultati.get("generato") or ""))
        commit = f"`{t.commit_poc[:7]}`" if t.commit_poc else "?"
        fonti.append(f"esiti dei test del PoC del {quando}, commit {commit}"
                     + (f" ([esecuzione]({run}))" if run else ""))
    else:
        fonti.append("test letti dal codice del PoC, **esiti non disponibili**")
    r = ["# 🔗 Tracciamento requisiti → test", "",
         f"_Aggiornato il {data_leggibile(datetime.now(timezone.utc).isoformat())}. "
         f"Fonti: {'; '.join(fonti)}. Generato da `scripts/tracciamento.py` del repository "
         f"[docs](https://github.com/{org}/docs). Visibile solo ai membri. "
         "Non modificatelo a mano: si sovrascrive._", ""]
    if t.avvisi:
        r += [f"> ⚠️ {a}" for a in t.avvisi] + [""]

    r += ["## In breve", "",
          "| | |", "|---|---:|"]
    if t.ha_esiti:
        r.append(f"| Obbligatori con verifica T e test superati | "
                 f"**{n['obbligatori_T_superati']}/{n['obbligatori_T']}** "
                 f"({percentuale(n['obbligatori_T_superati'], n['obbligatori_T'])}) |")
        r.append(f"| Obbligatori con verifica T parziali (altri test saltati o non eseguiti) | "
                 f"{n['obbligatori_T_parziali']} |")
        r.append(f"| Test superati sul totale degli eseguiti (MPC-TSR) | {test_success_rate(n)} |")
    r += [f"| Obbligatori con verifica T e almeno un test nel codice | "
          f"{n['obbligatori_T_con_test']}/{n['obbligatori_T']} |",
          f"| Requisiti con test non superati | {n['requisiti_falliti']} |",
          f"| Test che citano un requisito | {n['test_con_codice']}/{n['test']} |",
          f"| Test falliti o in errore · saltati | {n['test_falliti']} · {n['test_saltati']} |",
          f"| Codici citati ma assenti nell'AdR | {n['codici_sconosciuti']} |", ""]

    # cose da sistemare
    falliti = [(r_, p) for r_ in t.requisiti for p in r_.prove if p.esito in ("fallito", "errore")]
    mancanti = [r_ for r_ in t.requisiti if r_.priorita == "Obbligatorio" and r_.stato == "nessun-test"]
    if falliti or t.sconosciuti or mancanti:
        r += ["## 🔧 Da sistemare", ""]
    if falliti:
        r += ["**Requisiti con test non superati**", "",
              "| Requisito | Test | Dove | Esito | Messaggio |", "|---|---|---|---|---|"]
        r += [f"| {r_.codice} | {ids[id(p)]} {md(p.nome)} | {collegamento(p)} | "
              f"{ICONE_ESITO.get(p.esito, '')} {ESITI.get(p.esito)} | {md(p.messaggio) or '—'} |"
              for r_, p in falliti]
        r.append("")
    if t.sconosciuti:
        r += ["**Codici citati nei test ma assenti nell'Analisi dei Requisiti**", "",
              "| Codice | Test | Dove |", "|---|---|---|"]
        r += [f"| {c} | {ids[id(p)]} {md(p.nome)} | {collegamento(p)} |"
              for c, ps in sorted(t.sconosciuti.items()) for p in ps]
        r.append("")
    if mancanti:
        r += [f"**Requisiti obbligatori con verifica T senza nessun test** ({len(mancanti)})", "",
              ", ".join(r_.codice for r_ in mancanti), ""]

    legenda = " · ".join(f"{ICONE[s]} {etichetta}" for s, etichetta in STATI.items())
    r += ["## Requisiti", "", f"_{legenda}_", "",
          "| Requisito | Priorità | Ver. | Stato | Test |", "|---|---|---|---|---|"]
    for r_ in t.requisiti:
        test = ", ".join(f"{ICONE_ESITO.get(p.esito, '')} {ids[id(p)]}"
                         for p in sorted(r_.prove, key=lambda p: ids[id(p)])) or "—"
        r.append(f"| **{r_.codice}** | {r_.priorita} | {r_.verifica} | "
                 f"{ICONE[r_.stato]} {STATI[r_.stato]} | {test} |")

    r += ["", "## Test", "", "<details><summary>Tutti i test, con i requisiti che citano "
          f"({len(t.prove)})</summary>", "",
          "| ID | Test | Dove | Requisiti | Esito |", "|---|---|---|---|---|"]
    for p in sorted(t.prove, key=lambda p: ids[id(p)]):
        r.append(f"| {ids[id(p)]} | {md(p.nome)} | {collegamento(p)} | {', '.join(p.codici) or '—'} | "
                 f"{ICONE_ESITO.get(p.esito, '')} {ESITI.get(p.esito, p.esito)} |")
    r += ["", "</details>", "",
          "_Gli ID TP-nnn numerano i test di questa estrazione, in ordine di file e riga: "
          "se si aggiungono test cambiano. Un codice nel nome di un test dice che il test riguarda "
          "il requisito, non che lo verifichi tutto: la corrispondenza la controlla il Verificatore._", ""]
    return "\n".join(r)


def csv_tracciamento(t: Tracciamento) -> str:
    import csv
    import io
    ids = identificativi(t)
    uscita = io.StringIO()
    w = csv.writer(uscita)
    w.writerow(["requisito", "priorita", "verifica", "stato_requisito", "test", "nome_test",
                "file", "riga", "esito", "messaggio"])
    for r in t.requisiti:
        if not r.prove:
            w.writerow([r.codice, r.priorita, r.verifica, r.stato, "", "", "", "", "", ""])
        for p in sorted(r.prove, key=lambda p: ids[id(p)]):
            w.writerow([r.codice, r.priorita, r.verifica, r.stato, ids[id(p)], p.nome, p.file,
                        p.riga, p.esito or "", p.messaggio])
    for c, ps in sorted(t.sconosciuti.items()):
        for p in ps:
            w.writerow([c, "", "", "assente-nell-adr", ids[id(p)], p.nome, p.file, p.riga,
                        p.esito or "", p.messaggio])
    return uscita.getvalue()


def sostituisci_sezione(testo: str, contenuto: str) -> str:
    """Mette `contenuto` tra i marcatori del tracciamento: se ci sono già
    lo sostituisce, altrimenti lo aggiunge in fondo. Così si può rilanciare."""
    inizio, fine = f"<!-- {MARCATORE}:inizio -->", f"<!-- {MARCATORE}:fine -->"
    blocco = f"{inizio}\n{contenuto.strip()}\n{fine}"
    if inizio in testo and fine in testo:
        prima, resto = testo.split(inizio, 1)
        return prima + blocco + resto.split(fine, 1)[1]
    return testo.rstrip("\n") + ("\n\n" if testo.strip() else "") + blocco + "\n"


def scrivi_privato(t: Tracciamento, cartella: Path, org: str) -> list[str]:
    """Scrive i file del tracciamento nel repository privato. Restituisce i percorsi scritti."""
    scritti: list[str] = []

    def scrivi(relativo: str, testo: str) -> None:
        percorso = cartella / relativo
        percorso.parent.mkdir(parents=True, exist_ok=True)
        percorso.write_text(testo, encoding="utf-8")
        scritti.append(relativo)

    scrivi("tracciamento/README.md", markdown_privato(t, org))
    tabelle = tabelle_latex_tracciamento(t)
    for nome, contenuto in tabelle.items():
        scrivi(f"tabelle/{nome}", contenuto)
    scrivi("dati/tracciamento.csv", csv_tracciamento(t))

    # una riga nel cruscotto e la spiegazione nel leggimi delle tabelle
    n = numeri(t)
    pagina = url_privato(org, "tracciamento/README.md")
    if t.ha_esiti:
        dato = (f"obbligatori con verifica T e test superati "
                f"**{n['obbligatori_T_superati']}/{n['obbligatori_T']}**{parziali(n)}"
                f" · MPC-TSR **{test_success_rate(n)}**")
    else:
        dato = (f"obbligatori con verifica T e almeno un test nel codice "
                f"**{n['obbligatori_T_con_test']}/{n['obbligatori_T']}** (esiti non disponibili)")
    problemi = []
    if n["requisiti_falliti"]:
        problemi.append(f"{n['requisiti_falliti']} "
                        + ("requisito" if n["requisiti_falliti"] == 1 else "requisiti")
                        + " con test non superati")
    if n["codici_sconosciuti"]:
        problemi.append(f"{n['codici_sconosciuti']} "
                        + ("codice assente" if n["codici_sconosciuti"] == 1 else "codici assenti")
                        + " nell'AdR")
    riga = (f"## 🔗 Requisiti e test\n\n{dato}"
            + (f" · ⚠️ {', '.join(problemi)}" if problemi else "")
            + f" · [dettagli]({pagina})\n")
    for nome in ("README.md", "profile/README.md"):
        percorso = cartella / nome
        if percorso.exists():
            scrivi(nome, sostituisci_sezione(percorso.read_text(encoding="utf-8"), riga))
    leggimi = cartella / "tabelle" / "README.md"
    spiegazione = "\n".join([
        "## Tabelle del tracciamento requisiti-test", "",
        "Generate da `scripts/tracciamento.py` del repository `docs`, insieme al cruscotto.", "",
        "- `tracciamento-riepilogo`: requisiti per priorità, quanti con verifica T hanno test, "
        "quanti li superano tutti e quanti solo in parte. **È l'unica da copiare nel Piano di Qualifica**;",
        "- `tracciamento-requisiti`: per ogni requisito i test che lo citano (ID TP-nnn) e lo stato;",
        "- `tracciamento-test`: per ogni test il file, i requisiti citati e l'esito.", "",
        "Le ultime due servono solo per consultazione: gli ID TP-nnn cambiano quando si aggiungono "
        "test e non sono i codici TA e TS del Piano di Qualifica. La copertura non è la metrica "
        "MPD-RO, che si misura con i test di sistema.",
    ])
    testo = leggimi.read_text(encoding="utf-8") if leggimi.exists() else "# Tabelle\n"
    scrivi("tabelle/README.md", sostituisci_sezione(testo, spiegazione))
    return scritti


# --------------------------------------------------------------------------
#  Aspetto (stessi colori e caratteri del sito)
# --------------------------------------------------------------------------
MODELLO = """<!doctype html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Requisiti e test · {nome}</title>
<link rel="icon" href="logo.png" media="(prefers-color-scheme: light)">
<link rel="icon" href="logo-bianco.png" media="(prefers-color-scheme: dark)">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,500;12..96,700;12..96,800&family=Source+Sans+3:wght@400;600&display=swap" rel="stylesheet">
<style>{css}</style>
</head>
<body>
<nav class="barra" aria-label="Sito">
  <a class="marchio" href="index.html">
    <picture><source srcset="logo-bianco.png" media="(prefers-color-scheme: dark)"><img src="logo.png" alt="" width="32" height="32"></picture>
    <span>{nome}</span>
  </a>
  <div class="voci">{menu}</div>
</nav>
<header class="eroe">
  <h1>Requisiti e test</h1>
  <p class="descrizione">Quali requisiti dell'Analisi dei Requisiti sono citati dai test
    automatici del PoC, e con che esito. Un test cita un requisito con il codice nel nome,
    per esempio <code>test "… (RF-15)"</code>, o in un commento subito sopra.</p>
  <p class="fonti">{fonti}</p>
</header>
<main>
  {avvisi}
  <div class="schede">{schede}</div>
  <p class="nota-metodo">Un codice nel nome di un test dice che il test <em>riguarda</em> il
    requisito, non che lo verifichi tutto: la corrispondenza la controlla il Verificatore in
    revisione. Il PoC realizza solo una parte del prodotto, quindi è normale che molti requisiti
    non abbiano ancora un test. Gli stati qui sotto valgono per i test del PoC, non sostituiscono
    i test di sistema e di accettazione del Piano di Qualifica. <em>Parziale</em>: almeno un test
    superato, gli altri saltati o non eseguiti.</p>
  {tabella}
  {sconosciuti}
  {senza}
</main>
<script>{js}</script>
</body>
</html>
"""

CSS = """
:root {
  --carta: #f4f6fa; --superficie: #ffffff; --inchiostro: #12213a; --tenue: #5b6a82;
  --linea: #d8dee9; --blu: #14457a; --blu-chiaro: #e3ecf7; --ambra: #c9861a;
  --ambra-chiaro: #fbf0dc; --verde: #1f7a4d; --verde-chiaro: #e2f3ea;
  --rosso: #b3261e; --rosso-chiaro: #fbe5e3; --grigio-chiaro: #eceff4;
  --ombra: 0 1px 2px rgb(18 33 58 / .06), 0 8px 24px -12px rgb(18 33 58 / .18);
  --display: "Bricolage Grotesque", "Segoe UI", system-ui, sans-serif;
  --testo: "Source Sans 3", "Segoe UI", system-ui, sans-serif;
  color-scheme: light dark;
}
@media (prefers-color-scheme: dark) {
  :root { --carta: #0f1828; --superficie: #16223a; --inchiostro: #e7edf6; --tenue: #93a3bb;
          --linea: #273550; --blu: #86b4ea; --blu-chiaro: #1b2d4b; --ambra: #f0b44f;
          --ambra-chiaro: #33291a; --verde: #6fd3a0; --verde-chiaro: #17332a;
          --rosso: #ff8a80; --rosso-chiaro: #3a1d1d; --grigio-chiaro: #1d2a42;
          --ombra: 0 1px 2px rgb(0 0 0 / .3), 0 10px 30px -14px rgb(0 0 0 / .7); }
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; scroll-padding-top: 76px; }
body { margin: 0; background: var(--carta); color: var(--inchiostro);
       font: 16px/1.5 var(--testo); -webkit-font-smoothing: antialiased; }
a { color: var(--blu); }
:focus-visible { outline: 2px solid var(--blu); outline-offset: 3px; border-radius: 4px; }
.nascosto { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
code { font: 0.9em ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
       background: var(--grigio-chiaro); padding: 1px 5px; border-radius: 4px; }
.barra { position: sticky; top: 0; z-index: 10; display: flex; align-items: center; gap: 24px;
         padding: 10px max(16px, calc((100vw - 1240px) / 2));
         background: color-mix(in srgb, var(--carta) 82%, transparent);
         backdrop-filter: saturate(1.4) blur(14px); -webkit-backdrop-filter: saturate(1.4) blur(14px);
         border-bottom: 1px solid color-mix(in srgb, var(--linea) 70%, transparent); }
.marchio { display: flex; align-items: center; gap: 10px; text-decoration: none; color: inherit;
           font: 700 17px var(--display); white-space: nowrap; }
.marchio img { width: 32px; height: 32px; object-fit: contain; }
.voci { display: flex; gap: 4px; overflow-x: auto; scrollbar-width: none; }
.voci a { padding: 6px 12px; border-radius: 8px; text-decoration: none; color: var(--tenue);
          white-space: nowrap; font-weight: 600; font-size: 15px; }
.voci a:hover { color: var(--inchiostro); background: var(--blu-chiaro); }
.eroe, main { max-width: 1240px; margin: 0 auto; padding-left: 16px; padding-right: 16px; }
.eroe { padding-top: 48px; padding-bottom: 8px; }
h1 { font: 800 clamp(36px, 6vw, 64px)/1 var(--display); letter-spacing: -0.03em; margin: 0; }
h2 { font: 700 26px var(--display); letter-spacing: -0.01em; margin: 48px 0 12px; }
.descrizione { color: var(--tenue); margin: 12px 0 0; max-width: 75ch; }
.fonti { font-size: 14px; color: var(--tenue); margin: 12px 0 0; }
.tenue { color: var(--tenue); }
.avviso { background: var(--ambra-chiaro); border-left: 4px solid var(--ambra); border-radius: 8px;
          padding: 12px 16px; margin: 24px 0 0; }
.avviso ul { margin: 6px 0 0; padding-left: 20px; }
.schede { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 16px; margin-top: 24px; }
.scheda { background: var(--superficie); border: 1px solid var(--linea); border-radius: 12px;
          padding: 16px 18px; box-shadow: var(--ombra); border-top: 4px solid var(--linea); }
.scheda.blu { border-top-color: var(--blu); }
.scheda.rosso { border-top-color: var(--rosso); }
.scheda.ambra { border-top-color: var(--ambra); }
.scheda .valore { font: 800 34px/1.1 var(--display); font-variant-numeric: tabular-nums; }
.scheda .titolo { font-weight: 600; margin-top: 4px; }
.scheda .nota { font-size: 14px; color: var(--tenue); }
.nota-metodo { font-size: 14px; color: var(--tenue); margin: 16px 0 0; max-width: 100ch; }
.filtri { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0; align-items: center; }
.filtri button { font: inherit; font-size: 14px; font-weight: 600; color: var(--inchiostro);
                 background: var(--superficie); border: 1px solid var(--linea); border-radius: 999px;
                 padding: 5px 12px; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; }
.filtri button[aria-pressed="true"] { background: var(--blu); border-color: var(--blu); color: var(--carta); }
.filtri .conta { font-weight: 400; opacity: .75; font-variant-numeric: tabular-nums; }
.cerca { margin-left: auto; }
.cerca input { width: 260px; max-width: 100%; font: inherit; font-size: 14px; color: inherit; padding: 6px 12px;
               border: 1px solid var(--linea); border-radius: 8px; background: var(--superficie); }
.contatore { font-size: 14px; color: var(--tenue); margin: 4px 0 8px; }
.contenitore-tabella { overflow-x: auto; background: var(--superficie); border: 1px solid var(--linea);
                       border-radius: 12px; box-shadow: var(--ombra); }
table { width: 100%; border-collapse: collapse; font-size: 15px; }
th { text-align: left; font-size: 13px; text-transform: uppercase; letter-spacing: .04em; color: var(--tenue);
     padding: 10px 12px; border-bottom: 1px solid var(--linea); position: sticky; top: 0; background: var(--superficie); }
td { padding: 10px 12px; border-bottom: 1px solid var(--linea); vertical-align: top; }
tbody tr:last-child td { border-bottom: 0; }
td.codice { font-weight: 700; white-space: nowrap; font-variant-numeric: tabular-nums; }
td:nth-child(2) { min-width: 300px; }
td:nth-child(6) { min-width: 320px; }
td:nth-child(5) { white-space: nowrap; }
.stato, .esito { display: inline-block; font-size: 13px; font-weight: 600; padding: 2px 10px;
                 border-radius: 999px; white-space: nowrap; }
.pallino { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.s-parziale { background: var(--ambra-chiaro); color: var(--verde); }
.s-superato, .e-superato { background: var(--verde-chiaro); color: var(--verde); }
.s-fallito, .e-fallito, .e-errore { background: var(--rosso-chiaro); color: var(--rosso); }
.s-saltato, .e-saltato, .s-nessun-test { background: var(--ambra-chiaro); color: var(--ambra); }
.s-da-eseguire, .e-nd, .s-non-eseguito, .e-non-eseguito { background: var(--blu-chiaro); color: var(--blu); }
.s-non-previsto { background: var(--grigio-chiaro); color: var(--tenue); }
.pallino.s-superato { background: var(--verde); } .pallino.s-fallito { background: var(--rosso); }
.pallino.s-parziale { background: linear-gradient(90deg, var(--verde) 50%, var(--ambra) 50%); }
.pallino.s-saltato, .pallino.s-nessun-test { background: var(--ambra); }
.pallino.s-da-eseguire, .pallino.s-non-eseguito { background: var(--blu); }
.pallino.s-non-previsto { background: var(--tenue); }
details summary { cursor: pointer; font-weight: 600; color: var(--blu); white-space: nowrap; }
ul.prove { list-style: none; padding: 0; margin: 8px 0 0; display: grid; gap: 8px; }
.prova { display: grid; grid-template-columns: auto 1fr; gap: 10px; align-items: start; min-width: 280px; }
.nome-test { font-weight: 600; }
.dove { font-size: 13px; color: var(--tenue); word-break: break-all; }
.messaggio { font: 13px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; color: var(--tenue);
             margin-top: 2px; word-break: break-word; }
.messaggio.m-fallito, .messaggio.m-errore { color: var(--rosso); }
ul.elenco { padding-left: 20px; }
ul.elenco > li { margin-bottom: 12px; }
main { padding-bottom: 64px; }
@media (max-width: 700px) { .cerca { margin-left: 0; width: 100%; } .cerca input { width: 100%; } }
"""

JS = """
(() => {
  const righe = [...document.querySelectorAll('tbody tr')];
  const bottoni = [...document.querySelectorAll('[data-filtro]')];
  const cerca = document.getElementById('cerca');
  const contatore = document.getElementById('contatore');
  if (!righe.length) return;
  function aggiorna() {
    const attivi = { stato: [], priorita: [] };
    bottoni.forEach(b => { if (b.getAttribute('aria-pressed') === 'true') attivi[b.dataset.filtro].push(b.dataset.valore); });
    const testo = (cerca && cerca.value || '').trim().toLowerCase();
    let visibili = 0;
    righe.forEach(r => {
      const ok = (!attivi.stato.length || attivi.stato.includes(r.dataset.stato))
        && (!attivi.priorita.length || attivi.priorita.includes(r.dataset.priorita))
        && (!testo || r.dataset.cerca.includes(testo));
      r.hidden = !ok; if (ok) visibili++;
    });
    contatore.textContent = visibili === righe.length
      ? `${righe.length} requisiti` : `${visibili} requisiti su ${righe.length}`;
  }
  bottoni.forEach(b => b.addEventListener('click', () => {
    b.setAttribute('aria-pressed', b.getAttribute('aria-pressed') === 'true' ? 'false' : 'true');
    aggiorna();
  }));
  if (cerca) cerca.addEventListener('input', aggiorna);
  aggiorna();
})();
"""


# --------------------------------------------------------------------------
#  Avvio
# --------------------------------------------------------------------------
def pagina_di_emergenza(motivo: str) -> str:
    """Se qualcosa va storto la pagina esiste comunque e spiega cosa è successo."""
    return MODELLO.format(
        menu='<a href="index.html">Documenti</a>', nome="Git Push Team", css=CSS, js="", fonti="", schede="", tabella="",
        sconosciuti="", senza="",
        avvisi=f'<div class="avviso"><strong>Pagina non generata</strong><ul><li>{e(motivo)}</li></ul></div>')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pagina Requisiti e test del sito.")
    parser.add_argument("--docs", type=Path, default=ROOT, help="cartella del repository docs")
    parser.add_argument("--adr", type=Path, help="sorgente dell'Analisi dei Requisiti (predefinito: PB, poi RTB)")
    parser.add_argument("--poc", type=Path, help="cartella del repository poc (servono i file di test)")
    parser.add_argument("--risultati", type=Path, help="tracciamento.json scritto dalla CI del PoC")
    parser.add_argument("--repo-poc", default="", help="es. Git-Push-Team/poc, per i link ai file")
    parser.add_argument("--uscita", type=Path, default=ROOT / "site" / "tracciamento.html")
    parser.add_argument("--json", type=Path, help="salva anche i dati incrociati in JSON")
    parser.add_argument("--privato", type=Path,
                        help="cartella del repository .github-private: tabelle, pagina e CSV")
    parser.add_argument("--org", default="", help="organizzazione GitHub (predefinito: da --repo-poc)")
    parser.add_argument("--rigoroso", action="store_true",
                        help="termina con 1 se un test cita un codice assente nell'AdR")
    args = parser.parse_args(argv)

    try:
        t = costruisci(args.docs, args.poc, args.risultati, args.adr, args.repo_poc)
        args.uscita.parent.mkdir(parents=True, exist_ok=True)
        args.uscita.write_text(pagina(t), encoding="utf-8")
        if args.json:
            args.json.write_text(json.dumps({
                "numeri": numeri(t),
                "requisiti": [{"codice": r.codice, "priorita": r.priorita, "verifica": r.verifica,
                               "stato": r.stato, "test": [f"{p.file}:{p.riga}" for p in r.prove]}
                              for r in t.requisiti],
                "codici_assenti": {c: [f"{p.file}:{p.riga}" for p in ps] for c, ps in t.sconosciuti.items()},
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.privato:
            org = args.org or (t.repo_poc.split("/")[0] if "/" in t.repo_poc else "")
            scritti = scrivi_privato(t, args.privato, org)
            print(f"Repository privato: {len(scritti)} file ({', '.join(scritti)})")
        riepilogo = riepilogo_markdown(t)
        print(riepilogo)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(riepilogo + "\n")
        annota(t)
        print(f"Pagina scritta in {args.uscita}")
        return 1 if args.rigoroso and t.sconosciuti else 0
    except Exception as errore:      # mai fermare la pubblicazione del sito
        motivo = f"{type(errore).__name__}: {errore}"
        print(f"::warning title=Requisiti e test::Pagina non generata ({motivo})")
        try:
            args.uscita.parent.mkdir(parents=True, exist_ok=True)
            args.uscita.write_text(pagina_di_emergenza(motivo), encoding="utf-8")
        except OSError:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(main())
