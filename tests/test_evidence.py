import os, sys, tempfile, unittest, pathlib
from unittest import mock
os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "plugin"))
from hunch import evidence, workspace  # noqa: E402

PAGE = "Planos. Pacotes com até 3 usuários : R$ 359/mês Pacotes com até 5 usuários : R$ 419/mês. " + "Texto de enchimento. " * 120


class QuoteCheck(unittest.TestCase):
    def test_formatting_differences_still_match(self):
        self.assertEqual(evidence.quote_check("até 3 usuários: R$ 359 / mês", PAGE), "found")
        self.assertEqual(evidence.quote_check("“Pacotes com até 5 usuários” – R$ 419/mês", PAGE), "found")

    def test_whole_quote_must_match_not_just_its_start(self):
        # The old probe accepted the first 8 words; an invented tail must now fail.
        self.assertEqual(evidence.quote_check("Pacotes com até 3 usuários : R$ 359/mês com suporte 24 horas incluído", PAGE), "missing")

    def test_ellipsis_parts_in_order(self):
        self.assertEqual(evidence.quote_check("Pacotes com até 3 usuários ... até 5 usuários : R$ 419", PAGE), "found")
        self.assertEqual(evidence.quote_check("até 5 usuários : R$ 419 … Pacotes com até 3 usuários", PAGE), "missing")

    def test_fragments_and_partial_words_never_confirm(self):
        # a long part plus a 1-2 word fragment: the fragment proves nothing, so the whole quote is unverifiable
        self.assertEqual(evidence.quote_check("Pacotes com até 3 usuários ... 419", PAGE), "short")
        # partial words never match: "acotes" is not "Pacotes", "usuário" is not "usuários"
        self.assertEqual(evidence.quote_check("acotes com até 3 usuários", PAGE), "missing")
        self.assertEqual(evidence.quote_check("Pacotes com até 3 usuário", PAGE), "missing")


class StatusIndicators(unittest.TestCase):
    def test_url_ok_and_accepted_are_not_verified(self):
        iid = workspace.new("indicators " + self.id(), "answer", {})
        texts = ["Copper conducts electricity well", "Penguins swim underwater for food", "Volcanoes emit ash clouds",
                 "Satellites orbit planets in ellipses", "Oranges contain many seeds"]
        workspace.add_claims(iid, [{"text": t, "source_url": f"https://example.org/{i}"} for i, t in enumerate(texts)],
                             "alpha", "harvest", 1)
        for cid, st in (("c1", "url_ok"), ("c2", "accepted"), ("c3", "quote_found"), ("c4", "supported")):
            workspace.mark(iid, cid, status=st)
        workspace.use(iid, ["c1"])
        st = evidence.status(iid)
        self.assertEqual((st["verified"], st["quote_found"], st["supported"], st["url_ok_only"], st["relied_on"]),
                         (2, 1, 1, 1, 2))

    def test_short_and_unreadable_are_not_verdicts(self):
        self.assertEqual(evidence.quote_check("R$ 359", PAGE), "short")
        self.assertEqual(evidence.quote_check("a quote that is not on this tiny page", "<div id=app></div>"), "unreadable")
        self.assertEqual(evidence._quote_patch("R$ 359", PAGE)["status"], "url_ok")
        self.assertEqual(evidence._quote_patch("", PAGE), {"status": "url_ok"})


class VerifyClaims(unittest.TestCase):
    def setUp(self):
        self.iid = workspace.new("generic " + self.id(), "explore", {})
        workspace.add_claims(self.iid, [
            {"text": "price", "source_url": "https://example.org/p", "quote": "até 3 usuários: R$ 359 / mês"},
            {"text": "blocked", "source_url": "https://blocked.example/p", "quote": "Pacotes com até 5 usuários : R$ 419/mês"},
            {"text": "gone", "source_url": "https://example.org/404", "quote": "whatever this was about here"},
        ], "alpha", "harvest", 1)

    def fake_fetch(self, url, **_k):
        if "blocked" in url:
            return 403, ""
        if "404" in url:
            return 404, ""
        return 200, PAGE

    def test_statuses_and_archive_fallback(self):
        with mock.patch.object(evidence, "fetch", side_effect=self.fake_fetch), \
             mock.patch.object(evidence, "resolve_redirects", return_value=0), \
             mock.patch.object(evidence, "_sources_allowed", return_value=True), \
             mock.patch.object(evidence, "_archived_text", return_value=(PAGE, "20260101")), \
             mock.patch.object(evidence.netsafe, "check_url", return_value=None):
            evidence.verify_claims(self.iid)
        st = {r["text"]: r for r in workspace.claims(self.iid)}
        self.assertEqual(st["price"]["status"], "quote_found")
        self.assertEqual(st["blocked"]["status"], "quote_found")
        self.assertIn("archive copy", st["blocked"]["check"])
        self.assertEqual(st["gone"]["status"], "url_dead")

    def test_policy_blocks_fetching(self):
        with mock.patch.object(evidence, "_sources_allowed", return_value=False), \
             mock.patch.object(evidence, "fetch") as f:
            res = evidence.verify_claims(self.iid)
        self.assertIn("blocked", res)
        f.assert_not_called()


if __name__ == "__main__":
    unittest.main()
