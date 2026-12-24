"""The choice translation has a private artist-only wire contract."""
import unittest
from rooms import WordOption
from server import create_app


def options_event(events):
    return next(e["args"][0] for e in events if e["name"] == "word_options")


class ArtistTranslationTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app("sqlite+pysqlite:///:memory:")
        self.addCleanup(self.app.extensions["missions"].close)
        self.store = self.app.extensions["missions"]
        self.io = self.app.extensions["socketio"]

    def client(self):
        client = self.io.test_client(self.app)
        def clean():
            if client.is_connected():
                client.emit("leave_room",callback=True)
                client.disconnect()
        self.addCleanup(clean)
        return client

    def assert_private(self, events):
        self.assertNotIn("translationRu", str(events))
        self.assertNotIn("translation_ru", str(events))
        self.assertFalse(any(e["name"] == "word_options" for e in events))

    def test_existing_dictionary_translation_only_to_artist_and_resume(self):
        host, guesser, other = (self.client() for _ in range(3))
        host_ack = host.emit("create_room",{"name":"Artist","topic":"animals"},callback=True)
        code = host_ack["code"]
        guess_ack = guesser.emit("join_room",{"code":code,"name":"Reader"},callback=True)
        other.emit("join_room",{"code":code,"name":"Viewer"},callback=True)
        for c in (host,guesser,other):c.get_received()
        self.assertTrue(host.emit("start_game",callback=True)["ok"])
        offered = options_event(host.get_received())
        self.assertEqual(len(offered["options"]),3)
        for option in offered["options"]:
            mission=self.store.get_mission(option["id"])
            self.assertEqual(option,{"id":mission.id,"word":mission.word,
                                     "translationRu":mission.translation_ru.strip()})
            self.assertTrue(option["translationRu"])
        self.assert_private(guesser.get_received())
        self.assert_private(other.get_received())
        public=self.app.test_client().get("/api/topics").get_json()
        self.assertTrue(all(set(t)=={"id","name"} for t in public))
        self.assertNotIn("translationRu",str(public))

        # Active-room refresh preserves the private options exactly.
        host.disconnect()
        new=self.client()
        restored=new.emit("resume_room",{"code":code,"resumeToken":host_ack["resumeToken"]},callback=True)
        self.assertTrue(restored["ok"])
        self.assertEqual(restored["wordOptions"],offered)
        self.assertNotIn("translationRu",str(restored["room"]))
        self.assert_private(guesser.get_received())
        self.assert_private(other.get_received())

        guesser.disconnect()
        guesser=self.client()
        restored_guess=guesser.emit("resume_room",{"code":code,"resumeToken":guess_ack["resumeToken"]},callback=True)
        self.assertTrue(restored_guess["ok"])
        self.assertIsNone(restored_guess["wordOptions"])
        self.assertIsNone(restored_guess["chosenWord"])
        self.assertNotIn("translationRu",str(restored_guess))
        rejected=guesser.emit("choose_word",{"roundId":offered["roundId"],
                      "optionId":offered["options"][0]["id"]},callback=True)
        self.assertEqual(rejected["code"],"NOT_ARTIST")
        self.assertNotIn("translationRu",str(rejected))
        rejected_fetch=other.emit("request_canvas_state",{"roundId":offered["roundId"]},callback=True)
        self.assertTrue(rejected_fetch["ok"])
        self.assert_private(guesser.get_received())
        self.assert_private(other.get_received())

        word=offered["options"][0]["word"]
        self.assertTrue(new.emit("choose_word",{"roundId":offered["roundId"],
                         "optionId":offered["options"][0]["id"]},callback=True)["ok"])
        self.assert_private(guesser.get_received())
        self.assert_private(other.get_received())
        new.get_received()
        self.assertTrue(guesser.emit("guess",{"roundId":offered["roundId"],"answer":word},callback=True)["ok"])
        # Preserve the old server's deliberate personal hints exactly; do not
        # confuse the existing private hint response with new option leakage.
        hint_ack=other.emit("request_hint",{"roundId":offered["roundId"]},callback=True)
        self.assertTrue(hint_ack["ok"])
        self.assertEqual(hint_ack["remaining"],2)
        self.assertTrue(other.emit("guess",{"roundId":offered["roundId"],"answer":word},callback=True)["ok"])
        self.assert_private(new.get_received())
        self.assert_private(other.get_received())
        second=options_event(guesser.get_received())
        self.assertEqual(second["round"],2)
        self.assertTrue(all(o["translationRu"] for o in second["options"]))

    def test_missing_translation_is_explicit_null_and_public_serializer_stays_lean(self):
        for value in ("", "    ", " \t "):
            word=WordOption(1,"sample",("sample",),value)
            self.assertEqual(word.artist_option(),{"id":1,"word":"sample","translationRu":None})
            self.assertEqual(word.public(),{"id":1,"word":"sample"})
        supplied=WordOption(2,"sample",("sample",),"  existing translation  ")
        self.assertEqual(supplied.artist_option()["translationRu"],"existing translation")
