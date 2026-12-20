import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
import main
from monitor import probe

OK={"ok":True,"status_code":200,"latency_ms":42,"error":None}
BAD={"ok":False,"status_code":503,"latency_ms":77,"error":"HTTP 503"}
HEADERS={"X-PulseWatch-Request":"1"}

class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.old_db=main.DB
        main.DB=Path(self.temp.name)/"test.db"
        main.locks.clear()
        main.rates.clear()
        self.env=patch.dict(os.environ,{"APP_ENV":"development","REGISTRATION_KEY":"","ALLOW_REGISTRATION":"true","ALLOWED_HOSTS":"example.com","SMTP_HOST":"","SMTP_FROM":""})
        self.env.start()
        main.initialize()
        self.client=TestClient(main.app,headers=HEADERS)
        self.register(self.client,"alice@example.com")
    def tearDown(self):
        self.client.close()
        self.env.stop()
        main.DB=self.old_db
        self.temp.cleanup()
    def register(self,client,email,password="strong-password"):
        response=client.post("/api/auth/register",json={"email":email,"password":password})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()
    def create(self,client=None,url="https://example.com",name="Example",alerts=True):
        return (client or self.client).post("/api/monitors",json={"name":name,"url":url,"interval_seconds":60,"alerts_enabled":alerts})
    def age(self,mid):
        with main.database() as db:
            db.execute("UPDATE checks SET checked_at=0 WHERE monitor_id=?",(mid,))
    def check(self,mid,outcome):
        with patch("main.probe",return_value=outcome):
            return self.client.post(f"/api/monitors/{mid}/check")
    def test_auth_lifecycle_password_hash_and_csrf(self):
        self.assertTrue(self.client.cookies.get(main.COOKIE))
        with main.database() as db:
            stored=db.execute("SELECT password_hash FROM users").fetchone()[0]
            self.assertNotIn("strong-password",stored)
        self.assertEqual(self.client.get("/api/auth/me").json()["email"],"alice@example.com")
        self.assertEqual(self.client.post("/api/auth/logout",headers={"X-PulseWatch-Request":""}).status_code,403)
        self.assertEqual(self.client.post("/api/auth/logout").status_code,200)
        self.assertEqual(self.client.get("/api/monitors").status_code,401)
        self.assertEqual(self.client.post("/api/auth/login",json={"email":"alice@example.com","password":"wrong-password"}).status_code,401)
        self.assertEqual(self.client.post("/api/auth/login",json={"email":"alice@example.com","password":"strong-password"}).status_code,200)
    def test_monitor_metrics_and_events(self):
        mid=self.create().json()["id"]
        self.assertEqual(self.create().status_code,409)
        self.assertEqual(self.check(mid,OK).status_code,200)
        self.assertEqual(self.check(mid,BAD).status_code,429)
        self.age(mid);self.assertEqual(self.check(mid,BAD).status_code,200)
        self.age(mid);self.assertEqual(self.check(mid,BAD).status_code,200)
        self.age(mid);self.assertEqual(self.check(mid,OK).status_code,200)
        m=self.client.get("/api/monitors").json()[0]
        self.assertEqual(m["uptime"],50)
        self.assertEqual(m["check_count"],4)
        self.assertEqual(m["avg_latency"],42)
        events=self.client.get("/api/alerts").json()
        self.assertEqual([e["kind"] for e in events],["recovery","outage"])
        self.assertTrue(all(e["status"]=="skipped" for e in events))
    def test_owner_isolation(self):
        mid=self.create().json()["id"]
        with patch("main.probe",return_value=OK), TestClient(main.app,headers=HEADERS) as other:
            self.register(other,"bob@example.com")
            self.assertEqual(other.get("/api/monitors").json(),[])
            self.assertEqual(other.delete(f"/api/monitors/{mid}").status_code,404)
            self.assertEqual(other.post(f"/api/monitors/{mid}/check").status_code,404)
            self.assertEqual(other.put(f"/api/monitors/{mid}",json={"name":"x","url":"https://example.com","interval_seconds":60}).status_code,404)
            self.assertEqual(self.create(other).status_code,201)
    def test_edit_and_delete(self):
        mid=self.create().json()["id"];self.check(mid,OK)
        data={"name":"Renamed","url":"https://example.com","interval_seconds":300,"alerts_enabled":False}
        self.assertEqual(self.client.put(f"/api/monitors/{mid}",json=data).status_code,200)
        self.assertEqual(self.client.get("/api/monitors").json()[0]["check_count"],1)
        data["url"]="https://example.com/new"
        self.assertTrue(self.client.put(f"/api/monitors/{mid}",json=data).json()["history_reset"])
        self.assertEqual(self.client.get("/api/monitors").json()[0]["check_count"],0)
        self.assertEqual(self.client.delete(f"/api/monitors/{mid}").status_code,200)
        self.assertEqual(self.client.get("/api/monitors").json(),[])
    def test_verification_and_email_delivery(self):
        with patch("main.configured",return_value=True),patch("main.send_email") as mail:
            self.assertEqual(self.client.post("/api/auth/send-verification").status_code,200)
            token=mail.call_args.args[2].splitlines()[-1]
            self.assertEqual(self.client.post("/api/auth/verify",json={"token":"bad"}).status_code,400)
            self.assertEqual(self.client.post("/api/auth/verify",json={"token":token}).status_code,200)
            self.assertTrue(self.client.get("/api/auth/me").json()["verified"])
            mid=self.create().json()["id"];self.check(mid,BAD)
            self.assertEqual(self.client.get("/api/alerts").json()[0]["status"],"queued")
            asyncio.run(main.deliver_alerts_once())
            self.assertEqual(self.client.get("/api/alerts").json()[0]["status"],"sent")
            self.assertEqual(mail.call_args.args[0],"alice@example.com")
    def test_smtp_retry_and_disabled_alerts(self):
        with main.database() as db:
            db.execute("UPDATE users SET verified=1")
        with patch("main.configured",return_value=True),patch("main.send_email",side_effect=OSError):
            mid=self.create().json()["id"];self.check(mid,BAD)
            for _ in range(3):
                asyncio.run(main.deliver_alerts_once())
                with main.database() as db:db.execute("UPDATE alerts SET next_attempt=0")
            event=self.client.get("/api/alerts").json()[0]
            self.assertEqual(event["status"],"failed");self.assertEqual(event["attempts"],3)
            other=self.create(url="https://example.com/disabled",alerts=False).json()["id"]
            self.check(other,BAD)
            self.assertEqual(self.client.get("/api/alerts").json()[0]["status"],"skipped")
    def test_url_validation(self):
        for url in ("http://localhost","http://127.0.0.1","https://example.com:8080","https://user@example.com","ftp://example.com","https://unapproved.com"):
            self.assertEqual(self.create(url=url).status_code,400,url)
        with patch("monitor.socket.getaddrinfo",return_value=[(2,1,6,"",("127.0.0.1",443))]):
            self.assertFalse(probe("https://example.com")["ok"])
    def test_scheduled_check(self):
        self.create()
        with patch("main.probe",return_value=OK):
            with TestClient(main.app,headers=HEADERS) as live:
                live.cookies.update(self.client.cookies)
                for _ in range(40):
                    if live.get("/api/monitors").json()[0]["check_count"]:break
                    time.sleep(0.05)
                self.assertEqual(live.get("/api/monitors").json()[0]["uptime"],100)
    def test_static_and_health(self):
        self.assertIn("PulseWatch",self.client.get("/").text)
        self.assertEqual(self.client.get("/app.js").status_code,200)
        self.assertEqual(self.client.get("/api/health").json(),{"status":"ok"})
    def test_registration_key_and_secure_cookie(self):
        with patch.dict(os.environ,{"APP_ENV":"production","REGISTRATION_KEY":"invite"}):
            with TestClient(main.app,headers=HEADERS) as other:
                form={"email":"someone@example.com","password":"strong-password"}
                self.assertEqual(other.post("/api/auth/register",json=form).status_code,403)
                form["registration_key"]="invite"
                response=other.post("/api/auth/register",json=form)
                self.assertEqual(response.status_code,201)
                self.assertIn("Secure",response.headers["set-cookie"])
                self.assertIn("HttpOnly",response.headers["set-cookie"])
