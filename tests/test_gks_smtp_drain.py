"""Synthetic SMTP drain contract, using a real listener and real SQLite commits.

No production data, provider, relay or public port participates. Tests hold native
persistence behind deterministic barriers; cancelling an awaiter is not completion.
"""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from anetbbs.features.drain import DrainController, StaleGeneration
from anetbbs.mail import smtp_server as smtp


class SmtpDrainTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from flask import Flask
        from sqlalchemy.pool import NullPool
        from anetbbs.models import db, MailConfig, User
        self.temporary = tempfile.TemporaryDirectory(prefix='gks-smtp-drain-own-')
        self.root = Path(self.temporary.name)
        self.app = Flask('gks-synthetic-smtp-drain')
        self.app.config.update(SQLALCHEMY_DATABASE_URI='sqlite:///' + str(self.root/'mail.db'),
            SQLALCHEMY_ENGINE_OPTIONS={'poolclass':NullPool},TESTING=True,
            SECRET_KEY='synthetic-mail-drain-only')
        db.init_app(self.app)
        with self.app.app_context():
            db.create_all()
            user=User(username='synthetic_recipient', email='synthetic@example.invalid',
                      password_hash='!', email_enabled=True,email_local_part='recipient',
                      is_active=True,is_locked=False,is_verified=True)
            db.session.add(user)
            db.session.add(MailConfig(id=1,enabled=True,domain='bbs.example.invalid',
                min_access_level=100,max_message_size=1048576,max_recipients=1,
                max_attachments=0,mailbox_quota_bytes=10485760))
            db.session.commit()
        self.patches=[patch.object(smtp,'_flask_app',return_value=self.app),
                      patch.object(smtp,'_dnsbl_check',return_value=False)]
        for p in self.patches:p.start()
        self.controller=DrainController('smtp-test')
        self.coordinator=smtp.SmtpDrainCoordinator(self.controller,timeout=.03)
        await self.coordinator.start('127.0.0.1',0)
        self.address=self.coordinator.address[:2]
        self.writers=[]
        self.releases=[]

    async def asyncTearDown(self):
        from anetbbs.models import db
        for release in self.releases:release.set()
        for writer in self.writers:writer.close()
        await asyncio.wait_for(self.coordinator.finish(),5)
        for p in reversed(self.patches):p.stop()
        with self.app.app_context():
            db.session.remove();db.engine.dispose()
        self.temporary.cleanup()

    async def connect(self):
        reader,writer=await asyncio.open_connection(*self.address)
        self.writers.append(writer)
        self.assertTrue((await self.reply(reader)).startswith('220'))
        return reader,writer

    async def reply(self,reader):
        return (await asyncio.wait_for(reader.readline(),2)).decode().strip()

    async def command(self,reader,writer,text):
        writer.write((text+'\r\n').encode());await writer.drain()
        return await self.reply(reader)

    async def data(self,marker='synthetic-body'):
        reader,writer=await self.connect()
        for command in ['EHLO lab.invalid','MAIL FROM:<friend@example.invalid>',
                        'RCPT TO:<recipient@bbs.example.invalid>']:
            self.assertTrue((await self.command(reader,writer,command)).startswith('250'))
        self.assertTrue((await self.command(reader,writer,'DATA')).startswith('354'))
        return reader,writer

    async def send_body(self,writer,marker='synthetic-body'):
        writer.write(('From: friend@example.invalid\r\nTo: recipient@bbs.example.invalid\r\n'
                      'Subject: Synthetic drain\r\n\r\n'+marker+'\r\n.\r\n').encode())
        await writer.drain()

    async def until(self,predicate,timeout=3):
        deadline=asyncio.get_running_loop().time()+timeout
        while not predicate():
            if asyncio.get_running_loop().time()>deadline:self.fail('Synthetic barrier timed out')
            await asyncio.sleep(.005)

    async def drained(self,generation):
        await self.until(lambda:self.controller.poll(generation)['status']=='DRAINED')
        packet=self.controller.poll(generation)
        self.assertEqual(packet['active_total'],0)
        self.assertTrue(all(packet['gates'].values()))
        self.assertEqual(packet['generation'],generation)
        serialized=json.dumps(packet)
        self.assertNotIn('example.invalid',serialized)
        self.assertNotIn('synthetic-body',serialized)
        return packet

    def rows(self):
        with closing(sqlite3.connect(self.root/'mail.db')) as c:
            return c.execute('SELECT body,status FROM internet_mail ORDER BY id').fetchall()

    def held_persist(self,*,only_marker=None):
        original=smtp._persist;started=threading.Event();release=threading.Event()
        self.releases.append(release)
        def work(*args,**kwargs):
            if only_marker is None or only_marker.encode() in args[2]:
                started.set()
                if not release.wait(5):raise RuntimeError('Synthetic worker was not released')
            return original(*args,**kwargs)
        return patch.object(smtp,'_persist',side_effect=work),started,release

    async def test_idle_session_is_closed_and_new_admission_stops(self):
        reader,writer=await self.connect()
        gen=self.coordinator.request_drain()
        self.assertTrue((await self.reply(reader)).startswith('421'))
        await self.drained(gen)
        with self.assertRaises(OSError):await asyncio.open_connection(*self.address)
        self.assertEqual(self.rows(),[])

    async def test_data_not_yet_admitted_is_refused_without_persist(self):
        reader,writer=await self.connect()
        self.assertTrue((await self.command(reader,writer,'EHLO lab.invalid')).startswith('250'))
        gen=self.coordinator.request_drain()
        writer.write(b'DATA\r\n');await writer.drain()
        self.assertTrue((await self.reply(reader)).startswith('421'))
        await self.drained(gen);self.assertEqual(self.rows(),[])

    async def test_data_after_354_finishes_then_acknowledges_commit(self):
        reader,writer=await self.data()
        gen=self.coordinator.request_drain()
        self.assertNotEqual(self.controller.poll(gen)['status'],'DRAINED')
        await self.send_body(writer)
        self.assertTrue((await self.reply(reader)).startswith('250'))
        # A 250 is owed only after the actual InternetMail and notification commits.
        self.assertEqual(len(self.rows()),1)
        self.assertIn('synthetic-body',self.rows()[0][0])
        self.assertEqual(await self.reply(reader),'')
        await self.drained(gen)

    async def test_native_persist_holds_drain_past_timeout(self):
        hold,started,release=self.held_persist()
        with hold:
            reader,writer=await self.data();await self.send_body(writer)
            await self.until(started.is_set)
            gen=self.coordinator.request_drain()
            packet=self.controller.timeout_receipt(gen)
            self.assertEqual(packet['status'],'DRAIN_TIMEOUT')
            self.assertEqual(packet['active_counts']['smtp.persist'],1)
            self.assertEqual(self.rows(),[])
            release.set()
            self.assertTrue((await self.reply(reader)).startswith('250'))
            await self.drained(gen);self.assertEqual(len(self.rows()),1)

    async def test_cancelled_handler_does_not_lose_worker_or_its_context(self):
        hold,started,release=self.held_persist()
        with hold:
            reader,writer=await self.data();await self.send_body(writer)
            await self.until(started.is_set)
            session=next(iter(self.coordinator._sessions.values()))
            session.task.cancel()
            await self.until(lambda:not self.coordinator._sessions)
            gen=self.coordinator.request_drain()
            packet=self.controller.timeout_receipt(gen)
            self.assertEqual(packet['status'],'DRAIN_TIMEOUT')
            self.assertEqual(packet['active_counts'],{'smtp.persist':1})
            release.set();await self.drained(gen)
            self.assertEqual(len(self.rows()),1)

    async def test_session_timeout_never_relabels_native_work_finished(self):
        hold,started,release=self.held_persist()
        with hold,patch.object(smtp,'MAX_SESSION_SECONDS',.15):
            reader,writer=await self.data();await self.send_body(writer)
            await self.until(started.is_set)
            await self.until(lambda:not self.coordinator._sessions)
            gen=self.coordinator.request_drain()
            self.assertEqual(self.controller.timeout_receipt(gen)['status'],'DRAIN_TIMEOUT')
            self.assertEqual(self.controller.snapshot()['active_counts']['smtp.persist'],1)
            release.set();await self.drained(gen)
            self.assertEqual(len(self.rows()),1)

    async def test_persistence_failure_has_no_success_ack_or_row(self):
        with patch.object(smtp.limits,'check_quota_locked',side_effect=RuntimeError('Synthetic precommit fault')):
            reader,writer=await self.data()
            gen=self.coordinator.request_drain();await self.send_body(writer)
            self.assertTrue((await self.reply(reader)).startswith('451'))
            await self.drained(gen);self.assertEqual(self.rows(),[])

    async def test_delivery_refusal_during_drain_preserves_reply_and_no_row(self):
        with patch.object(smtp.limits,'check_quota_locked',side_effect=smtp.limits.DeliveryRefused('452 4.2.2 Synthetic quota','synthetic quota')):
            reader,writer=await self.data();gen=self.coordinator.request_drain()
            await self.send_body(writer)
            self.assertTrue((await self.reply(reader)).startswith('452'))
            await self.drained(gen);self.assertEqual(self.rows(),[])

    async def test_lost_peer_during_persist_preserves_committed_delivery(self):
        hold,started,release=self.held_persist()
        with hold:
            reader,writer=await self.data();await self.send_body(writer)
            await self.until(started.is_set);writer.close();await writer.wait_closed()
            gen=self.coordinator.request_drain();release.set();await self.drained(gen)
            self.assertEqual(len(self.rows()),1)
            # Whether the peer saw 250 is unknown: no exactly-once claim.

    async def test_resume_invalidates_old_generation_and_keeps_pending_mail(self):
        hold,started,release=self.held_persist(only_marker='first-held')
        with hold:
            first_r,first_w=await self.data();await self.send_body(first_w,'first-held')
            await self.until(started.is_set)
            oldgen=self.coordinator.request_drain()
            self.assertEqual(self.controller.timeout_receipt(oldgen)['status'],'DRAIN_TIMEOUT')
            self.coordinator.request_resume(expected_generation=oldgen)
            await self.until(lambda:self.coordinator.address is not None)
            with self.assertRaises(StaleGeneration):self.controller.poll(oldgen)
            self.assertEqual(self.controller.snapshot()['active_counts']['smtp.persist'],1)
            second_r,second_w=await self.data();await self.send_body(second_w,'second-delivered')
            self.assertTrue((await self.reply(second_r)).startswith('250'))
            self.assertTrue((await self.command(second_r,second_w,'QUIT')).startswith('221'))
            release.set()
            self.assertTrue((await self.reply(first_r)).startswith('250'))
            self.assertTrue((await self.command(first_r,first_w,'QUIT')).startswith('221'))
            newgen=self.coordinator.request_drain()
            self.assertNotEqual(oldgen,newgen)
            await self.drained(newgen)
            self.assertEqual(len(self.rows()),2)
            self.assertIn('first-held',self.rows()[1][0])
            self.assertIn('second-delivered',self.rows()[0][0])

    async def test_repeated_drain_keeps_generation_and_pending_counts(self):
        reader,writer=await self.data()
        first=self.coordinator.request_drain();second=self.coordinator.request_drain()
        self.assertEqual(first,second)
        self.assertEqual(self.controller.snapshot()['active_counts']['smtp.sessions'],1)
        await self.send_body(writer);self.assertTrue((await self.reply(reader)).startswith('250'))
        await self.drained(first)

    async def test_shutdown_waits_instead_of_cancelling_accepted_persist(self):
        hold,started,release=self.held_persist()
        with hold:
            reader,writer=await self.data();await self.send_body(writer)
            await self.until(started.is_set)
            monitor=asyncio.create_task(self.coordinator.monitor())
            gen=self.coordinator.request_drain(exit_when_drained=True)
            await asyncio.sleep(.08)
            self.assertFalse(monitor.done())
            self.assertEqual(self.controller.timeout_receipt(gen)['status'],'DRAIN_TIMEOUT')
            release.set();await asyncio.wait_for(monitor,3)
            await self.drained(gen);self.assertEqual(len(self.rows()),1)

    async def test_stale_resume_cannot_reopen_admission(self):
        reader,writer=await self.data()
        gen=self.coordinator.request_drain()
        with self.assertRaises(StaleGeneration):
            self.coordinator.request_resume(expected_generation='wrong-generation')
        self.assertTrue(self.coordinator.draining)
        self.assertIsNone(self.coordinator.address)
        self.assertEqual(self.controller.snapshot()['active_counts']['smtp.sessions'],1)
        await self.send_body(writer)
        self.assertTrue((await self.reply(reader)).startswith('250'))
        await self.drained(gen)

    async def test_serve_cancellation_waits_for_actual_native_completion(self):
        other=DrainController('smtp-cancel')
        ready=[]
        with patch.dict(os.environ,{'SMTP_LISTEN_HOST':'127.0.0.1','SMTP_LISTEN_PORT':'0'}):
            service=asyncio.create_task(smtp.serve(controller=other,
                install_signal_handlers=False,ready_callback=ready.append))
            await self.until(lambda:bool(ready))
            coordinator=ready[0]
            saved_address=self.address
            self.address=coordinator.address[:2]
            hold,started,release=self.held_persist()
            try:
                with hold:
                    reader,writer=await self.data();await self.send_body(writer)
                    await self.until(started.is_set)
                    service.cancel()
                    await asyncio.sleep(.04)
                    self.assertFalse(service.done())
                    self.assertTrue(other.is_draining)
                    self.assertEqual(other.snapshot()['active_counts']['smtp.persist'],1)
                    release.set()
                    await asyncio.gather(service,return_exceptions=True)
                    self.assertEqual(other.snapshot()['status'],'DRAINED')
                    self.assertEqual(other.snapshot()['active_total'],0)
                    self.assertEqual(len(self.rows()),1)
            finally:
                self.address=saved_address
                release.set()
                if not service.done():
                    coordinator.request_drain(exit_when_drained=True)
                    await asyncio.wait_for(asyncio.shield(service),3)


if __name__=='__main__':unittest.main()
