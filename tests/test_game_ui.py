"""Integration checks for the public lobby page, not just template source."""

import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import urlsplit

from server import create_app


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def nodes(self, tag):
        return [attrs for element, attrs in self.elements if element == tag]


class GamePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app("sqlite+pysqlite:///:memory:")
        cls.addClassCleanup(cls.app.extensions["missions"].close)
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.get("/") as response:
            self.assertEqual(response.status_code, 200)
            self.page = Page(response.get_data(as_text=True))

    def test_only_menu_is_initially_visible_and_all_screens_are_labelled(self):
        screens = {
            el["data-screen"]: el for el in self.page.nodes("section")
            if "data-screen" in el
        }
        self.assertEqual(set(screens), {"home", "create", "join", "lobby", "game", "results"})
        self.assertNotIn("hidden", screens["home"])
        for key in ("create", "join", "lobby", "game", "results"):
            self.assertIn("hidden", screens[key])
        ids = [e["id"] for _, e in self.page.elements if "id" in e]
        self.assertEqual(len(ids), len(set(ids)))
        for _, element in self.page.elements:
            for attr in ("aria-labelledby", "aria-describedby", "for"):
                for target in element.get(attr, "").split():
                    self.assertIn(target, ids)

    def test_ui_assets_are_local_and_load_in_dependency_order(self):
        scripts = self.page.nodes("script")
        self.assertEqual(
            [urlsplit(s["src"]).path.rsplit("/", 1)[-1] for s in scripts],
            ["socket.io.min.js", "ru.js", "canvas.js", "network.js", "game.js", "ossetian-input.js"],
        )
        self.assertTrue(all("defer" in s for s in scripts))
        urls = {s["src"] for s in scripts}
        urls.update(img["src"] for img in self.page.nodes("img"))
        urls.update(link["href"] for link in self.page.nodes("link"))
        for url in urls:
            with self.subTest(url=url):
                self.assertFalse(urlsplit(url).netloc)
                self.assertTrue(url.startswith("/static/"))
                with self.client.get(url) as res:
                    self.assertEqual(res.status_code, 200)
                    self.assertTrue(res.get_data())

    def test_svg_icons_resolve_to_real_symbols(self):
        uses = self.page.nodes("use")
        self.assertTrue(uses)
        paths = {urlsplit(use["href"]).path for use in uses}
        self.assertEqual(paths, {"/static/game/icons.svg"})
        with self.client.get(paths.pop()) as res:
            symbols = {
                node.get("id") for node in ET.fromstring(res.get_data()).iter()
                if node.tag.endswith("}symbol")
            }
        self.assertTrue(all(urlsplit(e["href"]).fragment in symbols for e in uses))

    def test_game_screen_exposes_choice_timer_chat_scores_and_rematch_without_hint_ui(self):
        ids = {e["id"] for _, e in self.page.elements if "id" in e}
        for element_id in (
            "choice-panel", "word-options", "artist-word", "timer",
            "guess-form", "guess-input", "guess-submit",
            "score-list", "chat-log", "results-list", "rematch",
            "portal-result", "portal-login-form", "portal-login",
            "portal-password", "portal-result-status", "retry-result",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(element_id, ids)

    def test_ossetian_insert_controls_are_only_on_name_and_guess(self):
        buttons = [e for e in self.page.nodes("button") if "data-ossetian-target" in e]
        self.assertEqual(len(buttons), 2)
        self.assertEqual({e["data-ossetian-target"] for e in buttons},
                         {"player-name", "guess-input"})
        self.assertTrue(all(e.get("type") == "button" and e.get("aria-label") for e in buttons))
        self.assertTrue(all("ӕ" in e["aria-label"] and "æ" not in e["aria-label"]
                            for e in buttons))

    def test_guessing_has_no_hint_button_panel_or_counter(self):
        ids = {e["id"] for _, e in self.page.elements if "id" in e}
        self.assertTrue({"request-hint", "hint-list", "hints-left"}.isdisjoint(ids))
        self.assertFalse(any("hints-row" in e.get("class", "").split()
                             or "hint-list" in e.get("class", "").split()
                             for _, e in self.page.elements))

    def test_canvas_template_contains_real_paper_and_private_tools(self):
        papers = [e for e in self.page.nodes("canvas") if "data-paper" in e]
        self.assertEqual(len(papers), 1)
        self.assertEqual((papers[0]["width"], papers[0]["height"]), ("400", "300"))
        tools = [e for _, e in self.page.elements if "data-tools" in e]
        self.assertEqual(len(tools), 1)
        self.assertIn("hidden", tools[0])
        confirms = [e for _, e in self.page.elements if "data-confirm-box" in e]
        self.assertEqual(len(confirms), 1)
        self.assertIn("hidden", confirms[0])
        self.assertEqual({e["data-tool"] for e in self.page.nodes("button") if "data-tool" in e},
                         {"brush", "eraser"})
        self.assertTrue(any("data-clear" in e for e in self.page.nodes("button")))
        self.assertTrue(any("data-confirm" in e for e in self.page.nodes("button")))

    def test_no_fake_players_controls_or_start_action_before_a3(self):
        buttons = {b["id"]: b for b in self.page.nodes("button") if "id" in b}
        self.assertIn("disabled", buttons["start-game"])
        self.assertIn("hidden", buttons["start-game"])
        self.assertNotIn("start_game", [b.get("value") for b in buttons.values()])
        self.assertFalse(any(e.get("class") == "player-row"
                             for _, e in self.page.elements))
        dialogs = self.page.nodes("dialog")
        self.assertEqual([d["id"] for d in dialogs], ["rules"])
        self.assertNotIn("open", dialogs[0])
