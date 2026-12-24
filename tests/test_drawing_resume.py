"""Drawing and resume contract through the current match/Socket.IO adapter."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread
from http.server import ThreadingHTTPServer
import re
from unittest.mock import patch

from flask import Flask
from flask_socketio import SocketIO

from realtime.rooms import register_room_events
from realtime.drawing import MAX_PACKETS, MAX_HISTORY_POINTS, RoundCanvas
from rooms import RoomStore, WordOption
from test_match_cycle import FakeClock, FakeTimers, OPTIONS
from test_portal_results import PortalStub
from server import create_app
from portal import Launch
from portal.client import Profile


class DrawingResumeTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.io = SocketIO(self.app, async_mode="threading")
        self.clock, self.grace_clock = FakeClock(), FakeClock()
        self.timers, self.resume_timers = FakeTimers(), FakeTimers()
        self.empty = []
        self.store = RoomStore(draw_options=lambda *_: OPTIONS, clock=self.clock)
        register_room_events(self.io, topic_exists=lambda topic: True, store=self.store,
                             timer_factory=self.timers, on_empty=self.empty.append,
                             resume_clock=self.grace_clock,
                             resume_timer_factory=self.resume_timers)
        self.clients, self.acks, self.code = self.create_team()
        self.artist, self.guess, self.other = self.clients
        self.room = self.store._rooms[self.code]
        self.assertTrue(self.artist.emit("start_game", callback=True)["ok"])
        self.rid = self.room.round_id
        for c in self.clients:
            c.get_received()

    def client(self):
        c = self.io.test_client(self.app)
        def clean():
            if c.is_connected():
                c.emit("leave_room", callback=True)
                c.disconnect()
        self.addCleanup(clean)
        return c

    def create_team(self, n=3):
        clients = [self.client() for _ in range(n)]
        acks = [clients[0].emit("create_room", {"name":"artist","topic":"animals"},callback=True)]
        code = acks[0]["code"]
        for i,c in enumerate(clients[1:]):
            acks.append(c.emit("join_room",{"code":code,"name":f"reader{i}"},callback=True))
        for c in clients:
            event_str = str(c.get_received())
            for ack in acks:
                self.assertNotIn(ack["resumeToken"], event_str)
        return clients, acks, code

    @staticmethod
    def packets(c, event):
        return [r["args"][0] for r in c.get_received() if r["name"] == event]

    def choose(self, c=None):
        c = c or self.artist
        ack = c.emit("choose_word",{"roundId":self.room.round_id,"optionId":1},callback=True)
        self.assertTrue(ack["ok"])
        return ack

    def packet(self, **kw):
        return {"roundId":self.room.round_id,"strokeId":"s1","sequence":0,
                "tool":"brush","color":"#11AA44","width":.01,
                "points":[{"x":.2,"y":.3}],**kw}

    def stroke(self, c=None, **kw):
        return (c or self.artist).emit("stroke",self.packet(**kw),callback=True)

    def state(self,c=None):
        c=c or self.guess
        ack = c.emit("request_canvas_state",{"roundId":self.room.round_id},callback=True)
        self.assertTrue(ack["ok"])
        return self.packets(c,"canvas_state")[0]

    def resume(self,c,i,**kw):
        data={"code":self.code,"resumeToken":self.acks[i]["resumeToken"],**kw}
        return c.emit("resume_room",data,callback=True)

    def test_artist_only_during_guessing_deadline_round(self):
        self.assertEqual(self.stroke()["code"],"INVALID_GAME_STATE")
        self.assertEqual(self.state()["revision"],0)
        self.choose()
        self.assertEqual(self.stroke(self.guess)["code"],"NOT_ARTIST")
        self.assertEqual(self.stroke(self.client())["code"],"NOT_IN_ROOM")
        self.assertEqual(self.stroke(roundId="older")["code"],"STALE_ROUND")
        self.assertEqual(self.stroke()["revision"],1)
        self.clock.value = self.room.phase_deadline
        self.assertEqual(self.stroke(strokeId="late")["code"],"PHASE_EXPIRED")
        self.assertEqual(self.artist.emit("clear_canvas",{"roundId":self.rid},callback=True)["code"],
                         "PHASE_EXPIRED")
        self.assertEqual(self.state()["revision"],1)

    def test_invalid_payloads_and_order_caps_without_partial_mutation(self):
        self.choose()
        invalid = [{"points":[{"x":x,"y":0}]} for x in (-.1,1.1,float("nan"),float("inf"),True)]
        invalid += [{"points":[]},{"points":[{"x":0,"y":0}]*65},{"width":0},{"width":True},
                    {"color":"red"},{"tool":"fill"},{"strokeId":[]},{"sequence":True},
                    {"roundId":self.rid,"unknown":1}]
        for kw in invalid:
            with self.subTest(kw=kw):
                self.assertEqual(self.stroke(**kw)["code"],"INVALID_STROKE")
        self.assertEqual(self.stroke(sequence=1)["code"],"STROKE_ORDER")
        with patch("realtime.drawing.MAX_HISTORY_POINTS",1):
            self.assertEqual(self.stroke()["revision"],1)
            self.assertEqual(self.stroke()["code"],"STROKE_ORDER")
            self.assertEqual(self.stroke(strokeId="s2")["code"],"CANVAS_FULL")
        with patch("realtime.drawing.MAX_PACKETS",1):
            self.assertEqual(self.stroke(strokeId="s2")["code"],"CANVAS_FULL")
        snap=self.state()
        self.assertEqual((snap["revision"],len(snap["strokes"])),(1,1))
        snap["strokes"][0]["points"][0]["x"]=0
        self.assertEqual(self.state()["strokes"][0]["points"][0]["x"],.2)
        self.assertEqual(self.artist.emit("clear_canvas",{"roundId":self.rid},callback=True)["revision"],2)
        self.assertEqual(self.stroke(strokeId="s2")["revision"],3)

    def test_actual_history_caps(self):
        cv=RoundCanvas("fixture")
        packet=self.packet(points=[{"x":0,"y":0}]*64)
        for i in range(MAX_HISTORY_POINTS//64):
            cv.append({**packet,"sequence":i})
        self.assertEqual(cv.point_count,32768)
        with self.assertRaisesRegex(ValueError,"Холст заполнен"):
            cv.append({**packet,"sequence":MAX_HISTORY_POINTS//64})
        cv.clear()
        for i in range(MAX_PACKETS):
            cv.append({**self.packet(),"sequence":i})
        self.assertEqual(len(cv.strokes),4096)
        with self.assertRaisesRegex(ValueError,"Холст заполнен"):
            cv.append({**self.packet(),"strokeId":"new"})
        self.assertEqual(cv.point_count,4096)

    def test_room_isolation_no_echo_and_new_round_reset(self):
        team, _, _ = self.create_team()
        self.choose()
        for c in self.clients+team: c.get_received()
        self.assertEqual(self.stroke()["revision"],1)
        self.assertEqual(self.stroke(sequence=1,tool="eraser")["revision"],2)
        self.assertEqual(self.packets(self.artist,"stroke"),[])
        self.assertEqual([x["revision"] for x in self.packets(self.guess,"stroke")],[1,2])
        self.assertEqual(self.state(self.other)["strokes"][-1]["tool"],"eraser")
        self.assertTrue(all(not c.get_received() for c in team))
        clear=self.artist.emit("clear_canvas",{"roundId":self.rid},callback=True)
        self.assertEqual(clear["revision"],3)
        for c in self.clients:
            self.assertEqual(self.packets(c,"clear_canvas"),[{"roundId":self.rid,"revision":3}])
        self.stroke(strokeId="after-clear")
        for c in (self.guess,self.other):
            self.assertTrue(c.emit("guess",{"roundId":self.rid,"answer":OPTIONS[0].word},callback=True)["ok"])
        self.assertNotEqual(self.room.round_id,self.rid)
        self.assertEqual(self.stroke(roundId=self.rid)["code"],"STALE_ROUND")
        self.assertEqual(self.state()["revision"],0)
        self.assertEqual(self.state()["strokes"],[])

    def test_rate_limit_and_reconnect_not_resetting_budget(self):
        self.choose()
        with patch("realtime.drawing.monotonic",return_value=0):
            for _ in range(100):
                self.assertTrue(self.artist.emit("clear_canvas",{"roundId":self.rid},callback=True)["ok"])
            self.assertEqual(self.stroke()["code"],"DRAWING_RATE")
            new = self.client()
            self.assertTrue(self.resume(new,0)["ok"])
            self.assertEqual(self.stroke(new)["code"],"DRAWING_RATE")
            for _ in range(4):self.assertTrue(self.state())
            self.assertEqual(self.guess.emit("request_canvas_state",{"roundId":self.rid},callback=True)["code"],"DRAWING_RATE")
        with patch("realtime.drawing.monotonic",return_value=1):
            self.assertTrue(self.stroke(new)["ok"])
            self.assertTrue(self.state())

    def test_resume_artist_in_choice_and_after_auto_choice_private(self):
        new = self.client()
        self.artist.disconnect()
        self.grace_clock.value+=1
        ack=self.resume(new,0)
        self.assertEqual(ack["playerId"],self.acks[0]["playerId"])
        self.assertEqual(ack["room"]["phase"],"choosing")
        self.assertEqual(ack["room"]["serverNow"],int(self.clock.value*1000))
        self.assertEqual(len(ack["wordOptions"]["options"]),3)
        self.assertIsNone(ack["chosenWord"])
        self.assertEqual(ack["canvas"]["revision"],0)
        self.assertTrue(self.resume_timers.created[0].cancelled)
        self.clock.value+=16
        self.timers.fire(self.timers.active()[-1])
        new.disconnect()
        again = self.client()
        after=self.resume(again,0)
        self.assertEqual(after["room"]["phase"],"guessing")
        self.assertEqual(after["chosenWord"]["word"],OPTIONS[0].word)
        self.assertEqual(after["wordOptions"]["chosenId"],1)
        self.assertEqual(after["canvas"]["roundId"],self.rid)
        self.assertEqual(self.stroke(again)["revision"],1)
        for c in (self.guess,self.other):
            self.assertNotIn(OPTIONS[0].word,str(c.get_received()))

    def test_resume_guesser_preserves_private_hints_guessed_score_and_canvas(self):
        self.choose()
        self.stroke()
        for _ in range(2):
            self.assertTrue(self.guess.emit("request_hint",{"roundId":self.rid},callback=True)["ok"])
        self.assertTrue(self.guess.emit("guess",{"roundId":self.rid,"answer":OPTIONS[0].word},callback=True)["ok"])
        deadline=self.room.phase_deadline
        self.guess.disconnect()
        renewed=self.client()
        ack=self.resume(renewed,1)
        self.assertTrue(ack["guessed"])
        self.assertEqual([h["index"] for h in ack["hints"]],[1,2])
        self.assertEqual([h["remaining"] for h in ack["hints"]],[2,1])
        self.assertEqual(ack["canvas"]["revision"],1)
        self.assertIsNone(ack["chosenWord"])
        self.assertIsNone(ack["wordOptions"])
        self.assertEqual(self.room.phase_deadline,deadline)
        self.assertEqual(ack["room"]["players"][1]["score"],1)
        self.assertEqual(renewed.emit("request_hint",{"roundId":self.rid},callback=True)["code"],"ALREADY_GUESSED")
        self.assertTrue(renewed.emit("guess",{"roundId":self.rid,"answer":OPTIONS[0].word},callback=True)["ok"])
        self.assertEqual(self.packets(renewed,"guess_result")[0]["reason"],"already_guessed")
        observer=self.client()
        oth=self.resume(observer,2)
        self.assertEqual(oth["hints"],[])
        self.assertFalse(oth["guessed"])
        self.assertIsNone(oth["chosenWord"])

    def test_overlapping_old_socket_cannot_steal_back_or_mutate(self):
        self.choose(); self.stroke()
        new=self.client()
        old_id=self.acks[0]["playerId"]
        ack=self.resume(new,0)
        self.assertEqual(ack["playerId"],old_id)
        self.assertEqual(self.packets(self.artist,"room_replaced"),[{}])
        self.assertEqual(self.stroke(self.artist,strokeId="old")["code"],"NOT_IN_ROOM")
        self.assertEqual(self.resume(self.artist,0)["code"],"INVALID_RESUME")
        self.assertEqual(self.artist.emit("create_room",{"name":"old","topic":"animals"},callback=True)["code"],"INVALID_RESUME")
        self.artist.emit("leave_room",callback=True)
        self.artist.disconnect()
        self.assertEqual(self.stroke(new,strokeId="new")["revision"],2)
        self.assertEqual(self.room.host_id,old_id)
        self.assertEqual(self.room.artist_id,old_id)
        self.assertEqual(len(self.room.players),3)
        # Room membership order is invariant across rebind.
        self.assertEqual([p.id for p in self.room.players.values()],[a["playerId"] for a in self.acks])

    def test_transport_disconnect_flag_precedes_old_disconnect_callback(self):
        self.choose()
        replacement = self.client()
        manager=self.io.server.manager
        old_sid=manager.sid_from_eio_sid(self.artist.eio_sid,"/")
        real=manager.is_connected
        # Simulate the transport marking its old SID disconnected before its
        # handler can acquire the dispatch lock. The old role still exists.
        with patch.object(manager,"is_connected",side_effect=lambda sid,ns:
                          False if sid==old_sid else real(sid,ns)):
            ack=self.resume(replacement,0)
        self.assertTrue(ack["ok"])
        self.assertEqual(self.resume(self.artist,0)["code"],"INVALID_RESUME")
        self.artist.disconnect()
        self.assertEqual(self.stroke(replacement)["revision"],1)

    def test_explicit_leave_and_expiry_reject_tokens_no_pause_or_duplicate_round(self):
        self.choose(); original_deadline=self.room.phase_deadline
        self.artist.disconnect()
        expire=self.resume_timers.created[0]
        self.assertEqual(expire.delay,120)
        self.assertEqual(self.room.phase_deadline,original_deadline)
        self.grace_clock.value+=121
        late=self.client()
        self.assertEqual(self.resume(late,0)["code"],"INVALID_RESUME")
        self.resume_timers.fire(expire)
        events=self.guess.get_received()
        ended=[e["args"][0] for e in events if e["name"]=="round_ended"]
        self.assertEqual(len(ended),1)
        self.assertEqual(ended[0]["reason"],"artist_left")
        self.assertEqual(self.room.status,"lobby")
        self.assertEqual(self.room.host_id,self.acks[1]["playerId"])
        expire.callback()  # a late duplicate callback is harmless
        self.assertEqual(self.guess.get_received(),[])
        self.assertEqual(self.resume(late,0)["code"],"INVALID_RESUME")
        self.guess.emit("leave_room",callback=True)
        self.assertEqual(self.resume(late,1)["code"],"INVALID_RESUME")

    def test_saved_tail_callback_cannot_evict_resumed_player(self):
        self.choose(); self.artist.disconnect()
        exp=self.resume_timers.created[-1]
        new=self.client()
        self.assertTrue(self.resume(new,0)["ok"])
        exp.callback()
        self.assertTrue(self.stroke(new)["ok"])
        self.assertEqual(self.room.round_id,self.rid)

    def test_two_resume_attempts_leave_exactly_one_member_and_old_socket_inert(self):
        self.choose()
        replacement = self.client()
        other = self.client()
        # Socket.IO's Python test client uses shared buffers; exercise both
        # arrivals serially and the old delayed messages after each takeover.
        self.assertTrue(self.resume(replacement,0)["ok"])
        self.assertTrue(self.resume(other,0)["ok"])
        self.assertEqual(self.resume(replacement,0)["code"],"INVALID_RESUME")
        self.assertFalse(self.stroke(replacement)["ok"])
        self.assertEqual(self.stroke(other)["revision"],1)
        self.assertEqual(sum(p.id==self.acks[0]["playerId"] for p in self.room.players.values()),1)

    def test_interleaved_resume_and_old_stroke_are_serialized(self):
        self.choose()
        replacement = self.client()
        gate = Barrier(2)
        def old_stroke():
            gate.wait()
            return self.stroke(self.artist)
        def resume():
            gate.wait()
            return self.resume(replacement,0)
        with ThreadPoolExecutor(max_workers=2) as pool:
            old_f, new_f = pool.submit(old_stroke), pool.submit(resume)
            old, new = old_f.result(), new_f.result()
        self.assertTrue(new["ok"])
        self.assertEqual(new["canvas"]["revision"],1 if old["ok"] else 0)
        self.assertEqual(self.stroke(self.artist,strokeId="after")["code"],"NOT_IN_ROOM")
        self.assertEqual(self.stroke(replacement,strokeId="after")["revision"],
                         new["canvas"]["revision"]+1)

    def test_no_resume_after_lobby_disconnect_or_wrong_token(self):
        team,acks,code=self.create_team()
        team[0].disconnect()
        fresh=self.client()
        for token in (None,acks[0]["playerId"],"a"*43,acks[0]["resumeToken"]):
            self.assertEqual(fresh.emit("resume_room",{"code":code,"resumeToken":token},callback=True)["code"],"INVALID_RESUME")
        self.assertEqual(self.resume(fresh,0,resumeToken=self.acks[1]["playerId"])["code"],"INVALID_RESUME")

    def test_expiring_all_detached_members_releases_room(self):
        for c in self.clients:c.disconnect()
        for t in self.resume_timers.created:
            if not t.cancelled:
                self.resume_timers.fire(t)
        self.assertNotIn(self.code,self.store._rooms)
        self.assertEqual(self.empty,[self.code])

    def test_match_completion_prunes_offline_before_rematch(self):
        # Offline artist in final round: round clock still advances, final lobby has
        # no ghost even when reconnect grace has not elapsed.
        self.choose()
        for c in (self.guess,self.other):
            c.emit("guess",{"roundId":self.rid,"answer":OPTIONS[0].word},callback=True)
        self.choose(self.guess)
        for c in (self.artist,self.other):
            c.emit("guess",{"roundId":self.room.round_id,"answer":OPTIONS[0].word},callback=True)
        self.choose(self.other)
        self.artist.disconnect()
        self.guess.emit("guess",{"roundId":self.room.round_id,"answer":OPTIONS[0].word},callback=True)
        self.clock.value=self.room.phase_deadline
        self.timers.fire(self.timers.active()[-1])
        self.assertTrue(self.room.finished)
        self.assertEqual(self.room.status,"lobby")
        self.assertEqual(len(self.room.players),2)
        self.assertEqual(self.room.host_id,self.acks[1]["playerId"])
        self.assertEqual(self.resume(self.client(),0)["code"],"INVALID_RESUME")
        self.assertEqual(self.guess.emit("rematch",callback=True)["code"],"TOO_FEW_PLAYERS")

class ResumePortalTests(unittest.TestCase):
    def setUp(self):
        self.stub = ThreadingHTTPServer(("127.0.0.1",0),PortalStub)
        self.stub.calls=[]
        self.stub.profiles={"alice":{"UserId":10,"Name":"Alice","Points":0},
                            "bob":{"UserId":11,"Name":"Bob","Points":0}}
        self.stub.accounts={}
        self.stub.fail_get=self.stub.fail_login=self.stub.lose_next_ack=False
        self.stub.fail_points=self.stub.applied_before_disconnect=0
        self.stub.points_error_status=429
        self.stub.points_receipt={"result":"points saved","Points":10}
        self.stub.rebind_after_points=None
        Thread(target=self.stub.serve_forever,daemon=True).start()
        self.addCleanup(self.stub.server_close)
        self.addCleanup(self.stub.shutdown)
        self.app=create_app("sqlite+pysqlite:///:memory:")
        self.addCleanup(self.app.extensions["missions"].close)
        self.app.config.update(PORTAL_BASE_URL=f"http://127.0.0.1:{self.stub.server_port}",
                               PORTAL_API_KEY="fixture-key")
        self.io=self.app.extensions["socketio"]
        self.store=self.app.extensions["rooms"]

    def ticket(self,sid):
        html=self.app.test_client().get("/start?sessionId="+sid).get_data(as_text=True)
        return re.search(r'data-portal-ticket="([^"]+)"',html)[1]

    def client(self,ticket=None):
        c=self.io.test_client(self.app,auth={"portalSession":ticket} if ticket else {})
        def close():
            if c.is_connected():
                c.emit("leave_room",callback=True)
                c.disconnect()
        self.addCleanup(close)
        c.get_received()
        return c

    def test_resume_requires_same_verified_portal_grant_and_preserves_awards(self):
        alice=self.client(self.ticket("alice"))
        guests=[self.client(),self.client()]
        host=alice.emit("create_room",{"name":"Alice","topic":"animals"},callback=True)
        code=host["code"]
        ids=[host["playerId"]]
        for c in guests:
            ids.append(c.emit("join_room",{"name":"Reader","code":code},callback=True)["playerId"])
        room=self.store._rooms[code]
        self.assertTrue(alice.emit("start_game",callback=True)["ok"])
        args={"code":code,"resumeToken":host["resumeToken"]}
        # Other registered portal user, local guest and contradictory cached
        # actor all have the room token but must not assume the role.
        wrong_actor=self.app.extensions["portal_launches"].add(
            Launch("alice",Profile(11,"Not Alice",0),"player"))
        for candidate in (self.client(self.ticket("bob")),self.client(),self.client(wrong_actor)):
            reject=candidate.emit("resume_room",args,callback=True)
            self.assertEqual(reject["code"],"INVALID_RESUME")
        alice.disconnect()
        # A fresh verified ticket of the same portal account and session works.
        new=self.client(self.ticket("alice"))
        ack=new.emit("resume_room",args,callback=True)
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["playerId"],host["playerId"])
        clients=[new,*guests]
        for _ in range(3):
            index=ids.index(room.artist_id)
            word=room.options[0]
            rid=room.round_id
            self.assertTrue(clients[index].emit("choose_word",{"roundId":rid,"optionId":word.id},callback=True)["ok"])
            for i,c in enumerate(clients):
                if i!=index:
                    self.assertTrue(c.emit("guess",{"roundId":rid,"answer":word.word},callback=True)["ok"])
        results=[e["args"][0] for e in new.get_received() if e["name"]=="portal_result"]
        self.assertEqual(results[-1]["state"],"saved")
        self.assertEqual(results[-1]["totalPoints"],6)
        posts=[row for row in self.stub.calls if row[0]=="POST"]
        self.assertEqual([row[1] for row in posts],["/api/sessions/alice/points"]*2)
        self.assertEqual([row[3]["points"] for row in posts],[3,3])
        self.assertTrue(all(row[2]=="fixture-key" for row in posts))

    def test_local_guest_token_cannot_attach_portal_identity(self):
        guest=self.client()
        ack=guest.emit("create_room",{"name":"local","topic":"objects"},callback=True)
        player=self.client(self.ticket("alice"))
        self.assertEqual(player.emit("resume_room",{"code":ack["code"],"resumeToken":ack["resumeToken"]},callback=True)["code"],
                         "INVALID_RESUME")
