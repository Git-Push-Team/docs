#!/usr/bin/env python3
"""
Prove automatiche della pagina "Requisiti e test".

    python3 scripts/test_tracciamento.py

Non usano la rete: lavorano su un'Analisi dei Requisiti e su un PoC finti,
in una cartella temporanea, quindi non toccano i vostri file.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tracciamento as T  # noqa: E402

ADR = r"""
\leavevmode\hypertarget{req:RF-01}{\textbf{RF-01}} & Il sistema deve riconoscere la persona \& il ruolo (\hyperref[uc:login]{UC1}). & Obbligatorio & T & \hyperref[uc:login]{UC1}, \mbox{Interno} \\
\leavevmode\hypertarget{req:RF-15}{\textbf{RF-15}} & Il sistema deve salvare la traccia. & Obbligatorio & T & \mbox{Interno} \\
\leavevmode\hypertarget{req:RF-35}{\textbf{RF-35}} & Il sistema deve fare una cosa
  descritta su due righe. & Desiderabile & T & \mbox{Interno} \\
\leavevmode\hypertarget{req:RQ-06}{\textbf{RQ-06}} & Nessun segreto nei log. & Obbligatorio & I & \mbox{Interno} \\
\leavevmode\hypertarget{req:RV-12}{\textbf{RV-12}} & Test senza rete. & Obbligatorio & T & \mbox{Interno} \\
"""

TEST_RB = '''require "test_helper"

class TracciaTest < ActiveSupport::TestCase
  test "una chiamata riuscita salva la traccia (RF-15)" do
    assert true
  end

  # RQ-06: il token non finisce nei log
  test "nessun campo contiene il testo dell'errore" do
    assert true
  end

  test "cita un codice tolto (RF-6)" do
    assert true
  end

  def test_senza_codice
    assert true
  end
end
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.cartella = tempfile.TemporaryDirectory()
        self.radice = Path(self.cartella.name)
        self.docs = self.radice / "docs"
        adr = self.docs / "RTB" / T.ADR
        adr.parent.mkdir(parents=True)
        adr.write_text(ADR, encoding="utf-8")
        adr.with_name("analisi-dei-requisiti.registro.tex").write_text(
            "% commento\n\\modifica{0.3.0}{2026-12-09}{a}{b}{Correzioni}\n"
            "\\modifica{0.2.0}{2026-11-30}{a}{b}{Prima}\n", encoding="utf-8")
        self.poc = self.radice / "poc"
        test_dir = self.poc / "concierge" / "test" / "trace"
        test_dir.mkdir(parents=True)
        (test_dir / "traccia_test.rb").write_text(TEST_RB, encoding="utf-8")

    def tearDown(self):
        self.cartella.cleanup()

    def risultati(self, voci: list[dict]) -> Path:
        percorso = self.radice / "tracciamento.json"
        percorso.write_text(json.dumps({"versione": 1, "generato": "2026-12-17T20:00:00Z",
                                        "repository": "Git-Push-Team/poc", "commit": "abc1234",
                                        "test": voci}), encoding="utf-8")
        return percorso


class Codici(unittest.TestCase):
    def test_formati(self):
        self.assertEqual(T.trova_codici("(RF-6) RF-15, rq-1 RQ-006 xRF-9 test_(RV-12)"),
                         ["RF-06", "RF-15", "RQ-06", "RV-12"])

    def test_non_attaccati_a_lettere_o_cifre(self):
        self.assertEqual(T.trova_codici("ARF-1 RF-1234 test_rf_15"), [])

    def test_latex(self):
        self.assertEqual(T.latex_in_testo(r"a \& b \hyperref[x]{UC1} \textbf{\textit{c}}~d -- e"),
                         "a & b UC1 c d – e")


class Requisiti(Base):
    def test_righe_anche_su_piu_linee(self):
        requisiti = T.leggi_requisiti(self.docs / "RTB" / T.ADR)
        self.assertEqual([r.codice for r in requisiti], ["RF-01", "RF-15", "RF-35", "RQ-06", "RV-12"])
        self.assertEqual(requisiti[2].descrizione, "Il sistema deve fare una cosa descritta su due righe.")
        self.assertEqual(requisiti[0].descrizione, "Il sistema deve riconoscere la persona & il ruolo (UC1).")
        self.assertEqual((requisiti[3].priorita, requisiti[3].verifica), ("Obbligatorio", "I"))

    def test_versione(self):
        self.assertEqual(T.versione_adr(self.docs / "RTB" / T.ADR), "0.3.0")


class TestDelCodice(Base):
    def test_nome_e_commento_sopra(self):
        prove = {p.nome: p for p in T.leggi_test(self.poc)}
        self.assertEqual(prove["una chiamata riuscita salva la traccia (RF-15)"].codici, ["RF-15"])
        self.assertEqual(prove["nessun campo contiene il testo dell'errore"].codici, ["RQ-06"])
        self.assertEqual(prove["senza codice"].codici, [])
        self.assertEqual(prove["una chiamata riuscita salva la traccia (RF-15)"].riga, 4)


class Incrocio(Base):
    def test_senza_esiti(self):
        t = T.costruisci(self.docs, self.poc, None)
        stati = {r.codice: r.stato for r in t.requisiti}
        self.assertEqual(stati, {"RF-01": "nessun-test", "RF-15": "da-eseguire", "RF-35": "nessun-test",
                                 "RQ-06": "da-eseguire", "RV-12": "nessun-test"})
        self.assertEqual(list(t.sconosciuti), ["RF-06"])
        self.assertFalse(t.ha_esiti)
        self.assertTrue(any("non disponibili" in a for a in t.avvisi))

    def test_con_esiti(self):
        f = "concierge/test/trace/traccia_test.rb"
        percorso = self.risultati([
            {"file": f, "riga": 4, "classe": "TracciaTest", "esito": "fallito", "messaggio": "Expected",
             "nome": "test_una_chiamata_riuscita_salva_la_traccia_(RF-15)"},
            {"file": f, "riga": 9, "classe": "TracciaTest", "esito": "superato",
             "nome": "test_nessun_campo_contiene_il_testo_dell'errore"},
            # un test generato a runtime: i codici arrivano solo dal nome eseguito
            {"file": "concierge/test/generati_test.rb", "riga": 3, "classe": "G", "esito": "saltato",
             "nome": "test_esempio_(RF-35)", "messaggio": "NotSupported"},
        ])
        t = T.costruisci(self.docs, self.poc, percorso)
        stati = {r.codice: r.stato for r in t.requisiti}
        self.assertEqual(stati["RF-15"], "fallito")
        self.assertEqual(stati["RQ-06"], "superato")      # codice dal commento sopra
        self.assertEqual(stati["RF-35"], "saltato")
        self.assertEqual(stati["RV-12"], "nessun-test")
        non_eseguiti = [p for p in t.prove if p.esito == "non-eseguito"]
        self.assertEqual(len(non_eseguiti), 2)             # RF-6 e test_senza_codice
        n = T.numeri(t)
        self.assertEqual((n["obbligatori_T"], n["obbligatori_T_superati"]), (3, 0))

    def test_parziale(self):
        f = "concierge/test/trace/traccia_test.rb"
        superato = {"file": f, "riga": 4, "nome": "test_a_(RF-15)", "esito": "superato"}
        for altro, atteso in [("superato", "superato"), ("saltato", "parziale"), ("fallito", "fallito")]:
            percorso = self.risultati([superato, {"file": "x.rb", "riga": 1, "nome": "test_b_(RF-15)",
                                                  "esito": altro}])
            t = T.costruisci(self.docs, self.poc, percorso)
            self.assertEqual(next(r.stato for r in t.requisiti if r.codice == "RF-15"), atteso)
            n = T.numeri(t)
            self.assertEqual(n["obbligatori_T_superati"], int(atteso == "superato"))
            self.assertEqual(n["obbligatori_T_parziali"], int(atteso == "parziale"))

    def test_test_success_rate(self):
        # un solo test fallito non deve sparire nell'arrotondamento
        for superati, falliti, atteso in [(0, 0, "–"), (10, 0, "100%"), (1999, 1, "99,9%"), (1, 1, "50%")]:
            self.assertEqual(T.test_success_rate({"test_superati": superati, "test_falliti": falliti}), atteso)

    def test_esito_sconosciuto_diventa_errore(self):
        percorso = self.risultati([{"file": "x.rb", "riga": 1, "nome": "test_x_(RF-01)", "esito": "boh"}])
        t = T.costruisci(self.docs, None, percorso)
        self.assertEqual(t.requisiti[0].stato, "fallito")


class Robustezza(Base):
    def esegui(self, *argomenti: str) -> tuple[int, str]:
        uscita = io.StringIO()
        with redirect_stdout(uscita):
            codice = T.main(list(argomenti))
        return codice, uscita.getvalue()

    def test_pagina_completa(self):
        pagina = self.radice / "site" / "tracciamento.html"
        codice, _ = self.esegui("--docs", str(self.docs), "--poc", str(self.poc),
                                "--repo-poc", "Git-Push-Team/poc", "--uscita", str(pagina))
        self.assertEqual(codice, 0)
        testo = pagina.read_text(encoding="utf-8")
        self.assertIn("RF-15", testo)
        self.assertIn("Codici citati nei test ma assenti", testo)
        self.assertIn("https://github.com/Git-Push-Team/poc/blob/", testo)

    def test_niente_di_niente_non_fallisce(self):
        pagina = self.radice / "vuoto" / "tracciamento.html"
        codice, _ = self.esegui("--docs", str(self.radice / "manca"), "--poc", str(self.radice / "manca"),
                                "--risultati", str(self.radice / "manca.json"), "--uscita", str(pagina))
        self.assertEqual(codice, 0)
        self.assertIn("Analisi dei Requisiti non trovata", pagina.read_text(encoding="utf-8"))

    def test_json_rotto_non_fallisce(self):
        rotto = self.radice / "rotto.json"
        rotto.write_text("{non è json", encoding="utf-8")
        pagina = self.radice / "site" / "t.html"
        codice, _ = self.esegui("--docs", str(self.docs), "--poc", str(self.poc),
                                "--risultati", str(rotto), "--uscita", str(pagina))
        self.assertEqual(codice, 0)
        self.assertIn("non si legge", pagina.read_text(encoding="utf-8"))

    def test_rigoroso(self):
        codice, _ = self.esegui("--docs", str(self.docs), "--poc", str(self.poc), "--rigoroso",
                                "--uscita", str(self.radice / "t.html"))
        self.assertEqual(codice, 1)                        # c'è RF-6, che non esiste


class RepositoryPrivato(Base):
    """--privato: tabelle e pagina nel repository .github-private, come il cruscotto."""

    def prepara(self) -> Path:
        privato = self.radice / "privato"
        (privato / "profile").mkdir(parents=True)
        (privato / "tabelle").mkdir()
        (privato / "README.md").write_text("# Cruscotto\n\nore\n", encoding="utf-8")
        (privato / "profile" / "README.md").write_text("# Cruscotto\n", encoding="utf-8")
        (privato / "tabelle" / "README.md").write_text("# Tabelle per il Piano di Progetto\n", encoding="utf-8")
        return privato

    def esegui(self, privato: Path) -> int:
        f = "concierge/test/trace/traccia_test.rb"
        percorso = self.risultati([
            {"file": f, "riga": 4, "classe": "TracciaTest", "esito": "fallito", "messaggio": "Expected | 1",
             "nome": "test_una_chiamata_riuscita_salva_la_traccia_(RF-15)"}])
        with redirect_stdout(io.StringIO()):
            return T.main(["--docs", str(self.docs), "--poc", str(self.poc), "--risultati", str(percorso),
                           "--repo-poc", "Git-Push-Team/poc", "--uscita", str(self.radice / "p.html"),
                           "--privato", str(privato)])

    def test_file_scritti(self):
        privato = self.prepara()
        self.assertEqual(self.esegui(privato), 0)
        for nome in ["tracciamento/README.md", "dati/tracciamento.csv", "tabelle/tracciamento-riepilogo.tex",
                     "tabelle/tracciamento-requisiti.tex", "tabelle/tracciamento-test.tex"]:
            self.assertTrue((privato / nome).exists(), nome)
        pagina = (privato / "tracciamento" / "README.md").read_text(encoding="utf-8")
        self.assertIn("| RF-15 |", pagina)
        self.assertIn("Expected \\| 1", pagina)          # il | nella cella è protetto
        self.assertIn("RF-06", pagina)                       # codice assente nell'AdR
        csv = (privato / "dati" / "tracciamento.csv").read_text(encoding="utf-8")
        self.assertIn("RF-15,Obbligatorio,T,fallito,TP-", csv)

    def test_rilanciare_non_duplica(self):
        privato = self.prepara()
        self.esegui(privato)
        self.esegui(privato)
        for nome in ["README.md", "profile/README.md", "tabelle/README.md"]:
            testo = (privato / nome).read_text(encoding="utf-8")
            self.assertEqual(testo.count("<!-- tracciamento:inizio -->"), 1, nome)
            self.assertEqual(testo.count("<!-- tracciamento:fine -->"), 1, nome)
        self.assertTrue((privato / "README.md").read_text(encoding="utf-8").startswith("# Cruscotto\n\nore"))
        self.assertIn("https://github.com/Git-Push-Team/.github-private/blob/HEAD/tracciamento/README.md",
                      (privato / "profile" / "README.md").read_text(encoding="utf-8"))

    def test_latex(self):
        privato = self.prepara()
        self.esegui(privato)
        test = (privato / "tabelle" / "tracciamento-test.tex").read_text(encoding="utf-8")
        self.assertIn(r"traccia\_\allowbreak{}test.rb:4", test)
        self.assertIn(r"\begin{longtable}", test)
        self.assertIn(r"cita un codice tolto (RF-6)", test)
        requisiti = (privato / "tabelle" / "tracciamento-requisiti.tex").read_text(encoding="utf-8")
        self.assertIn("RF-15 & Obbligatorio & T & TP-", requisiti)
        self.assertEqual(T.tex("a_b & 50% #1 {x}"), r"a\_b \& 50\% \#1 \{x\}")
        self.assertEqual(T.tex("a\\b"), r"a\textbackslash{}b")

    def test_riepilogo_latex(self):
        privato = self.prepara()
        self.esegui(privato)
        riepilogo = (privato / "tabelle" / "tracciamento-riepilogo.tex").read_text(encoding="utf-8")
        # requisiti, verifica T, con test, superati, parziali, copertura
        self.assertIn(r"Obbligatorio & 4 & 3 & 1 & 0 & 0 & 0\,\% \\", riepilogo)
        self.assertIn(r"\textbf{Totale} & 5 & 4 & 1 & 0 & 0 & 0\,\% \\", riepilogo)
        self.assertIn("% Per il Piano di Qualifica.", riepilogo)


if __name__ == "__main__":
    unittest.main(verbosity=2)
