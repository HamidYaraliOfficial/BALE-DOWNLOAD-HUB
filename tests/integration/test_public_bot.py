"""Public bot users: anyone can send a link and gets the file back in THEIR OWN chat."""
import os
import time

import pytest

from app.integrations.bale.adapter import IncomingMessage
from tests.conftest import make_ctx, wait_status
from tests.helpers import FakeBale, PAYLOAD_SHA


def msg(uid, text, chat_type="private", cid=None):
    return IncomingMessage(update_id=1, message_id=1, chat_id=cid or uid, chat_type=chat_type, user_id=uid,
                           username="u", first_name="F", text=text)


def texts(fake):
    return [m["text"] for m in fake.sent_messages]


def wait_texts(fake, n, timeout=15):
    end = time.time() + timeout
    while time.time() < end and len(fake.sent_messages) < n:
        time.sleep(0.05)
    return texts(fake)


@pytest.fixture
def pub(tmp_path, server):
    fake = FakeBale()
    c = make_ctx(tmp_path, fake, bale={"public_access": True}, download={"auto_retry": False},
                 security={"public_rate_limit_per_min": 100})
    c.sm.update({"general": {"language": "en"}})
    c.downloads.start()
    yield c, fake, server
    c.shutdown()


def delivered_to(fake, uid):
    return [s for s in fake.sent if str(s["chat_id"]) == str(uid)]


def test_stranger_can_download_and_receives_the_file_in_their_own_chat(pub):
    c, fake, srv = pub
    c.bot.handle(msg(777, f"please {srv.url('/small.pdf')}"))
    out = wait_texts(fake, 1)
    assert "Queued" in out[0] and "send it to you here" in out[0]
    job = c.repo.list_jobs()[0]
    assert job["source"] == "bot" and job["requester_id"] == 777 and job["meta"]["deliver_chat_id"] == 777
    wait_status(c, job["id"], ("completed",))
    got = delivered_to(fake, 777)
    assert len(got) == 1 and got[0]["filename"] == "doc.pdf" and got[0]["method"] == "sendDocument"
    assert "doc.pdf" in got[0]["caption"]
    # nothing went to the channel, temp data is gone
    assert [s for s in fake.sent if str(s["chat_id"]) != "777"] == []
    assert os.listdir(c.cleanup.base_dir()) == []
    assert c.repo.list_publishes(job_id=job["id"])[0]["channel_label"] == "user:777"


def test_real_bytes_reach_the_user_with_matching_hash(pub):
    c, fake, srv = pub
    c.bot.handle(msg(778, srv.url("/file.bin")))
    wait_texts(fake, 1)
    job = c.repo.list_jobs()[0]
    wait_status(c, job["id"], ("completed",))
    assert delivered_to(fake, 778)[0]["sha256"] == PAYLOAD_SHA


def test_works_without_any_channel_configured(tmp_path, server):
    fake = FakeBale()
    c = make_ctx(tmp_path, fake, bale={"public_access": True})
    for ch in c.repo.list_channels():
        c.repo.delete_channel(ch["id"])
    c.downloads.start()
    try:
        c.bot.handle(msg(779, server.url("/pic.jpg")))
        wait_texts(fake, 1)
        job = c.repo.list_jobs()[0]
        wait_status(c, job["id"], ("completed",))
        got = delivered_to(fake, 779)
        assert got and got[0]["method"] == "sendPhoto"
    finally:
        c.shutdown()


def test_two_users_can_request_the_same_link_and_both_get_it(pub):
    c, fake, srv = pub
    c.downloads.queue.pause_queue("t")
    c.bot.handle(msg(801, srv.url("/small.pdf")))
    c.bot.handle(msg(802, srv.url("/small.pdf")))
    wait_texts(fake, 2)
    assert all("Queued" in t for t in texts(fake))
    c.downloads.queue.resume_queue()
    for j in c.repo.list_jobs():
        wait_status(c, j["id"], ("completed",))
    assert len(delivered_to(fake, 801)) == 1 and len(delivered_to(fake, 802)) == 1
    # the same user asking again while the first is still queued is a duplicate
    c.downloads.queue.pause_queue("t")
    c.bot.handle(msg(801, srv.url("/pic.jpg")))
    c.bot.handle(msg(801, srv.url("/pic.jpg")))
    out = wait_texts(fake, 4)
    assert any("Already in the queue" in t for t in out[-2:])        # replies may arrive in either order


def test_a_file_already_sent_to_someone_else_can_be_requested_again(pub):
    c, fake, srv = pub
    for uid in (811, 812):
        c.bot.handle(msg(uid, srv.url("/small.pdf")))
        wait_texts(fake, 1 if uid == 811 else 2)
        for j in c.repo.list_jobs():
            wait_status(c, j["id"], ("completed",))
    assert len(delivered_to(fake, 811)) == 1 and len(delivered_to(fake, 812)) == 1
    c.bot.handle(msg(811, srv.url("/small.pdf")))          # same user, same link again: allowed once finished
    wait_texts(fake, 3)
    assert "Queued" in texts(fake)[-1]


def test_public_limits_file_size_quota_parallel_jobs_and_links(pub):
    c, fake, srv = pub
    c.sm.update({"security": {"public_max_file_mb": 1}})
    c.bot.handle(msg(901, srv.url("/file.bin")))                      # 3 MB > 1 MB
    assert "larger than the allowed size" in wait_texts(fake, 1)[-1] and c.repo.list_jobs() == []
    c.sm.update({"security": {"public_max_file_mb": 50, "public_max_active_jobs": 1}})
    c.downloads.queue.pause_queue("t")
    c.bot.handle(msg(901, srv.url("/small.pdf")))
    wait_texts(fake, 2)                                        # replies are produced by worker threads
    c.bot.handle(msg(901, srv.url("/pic.jpg")))
    out = wait_texts(fake, 3)
    assert "Queued" in out[1] and "maximum number of downloads" in out[2]
    c.sm.update({"security": {"public_max_active_jobs": 10, "public_daily_quota_mb": 1}})
    c.bot.handle(msg(902, srv.url("/file.bin")))
    assert "quota" in wait_texts(fake, 4)[-1].lower()
    c.sm.update({"security": {"public_daily_quota_mb": 300, "public_max_links_per_message": 2}})
    c.bot.handle(msg(903, f"{srv.url('/small.pdf')} {srv.url('/pic.jpg')} {srv.url('/small.pdf?x=1')}"))
    out = wait_texts(fake, 5)[-1]
    assert out.count("✅") == 2 and "first 2 links" in out


def test_public_rate_limit_is_separate_from_staff(pub):
    c, fake, srv = pub
    c.sm.update({"security": {"public_rate_limit_per_min": 2, "rate_limit_per_min": 50}})
    c.repo.add_user(10, "Boss", "SUPER_ADMIN")
    for _ in range(4):
        c.bot.handle(msg(950, "/status"))
    assert sum("Too many requests" in t for t in texts(fake)) == 2
    n = len(fake.sent_messages)
    for _ in range(4):
        c.bot.handle(msg(10, "/status"))
    assert sum("Too many requests" in t for t in texts(fake)[n:]) == 0


def test_guest_cannot_use_admin_features_or_see_other_peoples_jobs(pub):
    c, fake, srv = pub
    c.repo.add_user(10, "Boss", "SUPER_ADMIN")
    c.downloads.queue.pause_queue("t")
    other = c.downloads.add_job(srv.url("/small.pdf"), "bot", 10, deliver_chat_id=10, no_channel=True).job
    for cmd in ("/users", "/adduser 5 admin", "/block 10", "/removeuser 10", "/pause", "/resume"):
        c.bot.handle(msg(960, cmd))
    assert all("role does not allow" in t for t in texts(fake)[-6:]), texts(fake)[-6:]
    assert c.repo.get_user(10)["blocked"] is False and not c.repo.get_user(5)
    c.bot.handle(msg(960, "/queue"))
    assert "empty" in texts(fake)[-1].lower() and other["id"][:8] not in texts(fake)[-1]
    c.bot.handle(msg(960, f"/cancel {other['id'][:8]}"))
    assert "No unique running job" in texts(fake)[-1] and c.repo.get_job(other["id"])["status"] == "waiting"
    c.bot.handle(msg(960, "/cancel all"))
    assert "0 job" in texts(fake)[-1] and c.repo.get_job(other["id"])["status"] == "waiting"
    c.bot.handle(msg(960, "/status"))
    assert "Your active downloads" in texts(fake)[-1] and "Active:" not in texts(fake)[-1]


def test_guest_controls_only_their_own_jobs(pub):
    c, fake, srv = pub
    c.downloads.queue.pause_queue("t")
    c.bot.handle(msg(970, srv.url("/small.pdf")))
    wait_texts(fake, 1)
    jid = c.repo.list_jobs()[0]["id"]
    c.bot.handle(msg(970, "/queue"))
    assert jid[:8] in texts(fake)[-1]
    c.bot.handle(msg(970, f"/pause {jid[:8]}"))
    assert c.repo.get_job(jid)["status"] == "paused"
    c.bot.handle(msg(970, f"/resume {jid[:8]}"))
    assert c.repo.get_job(jid)["status"] == "waiting"
    c.bot.handle(msg(970, "/cancel all"))
    assert c.repo.get_job(jid)["status"] == "cancelled" and "1 job" in texts(fake)[-1]
    assert not (c.cleanup.base_dir() / jid).exists()


def test_blocked_public_user_is_denied_and_unknown_ids_can_be_blocked(pub):
    c, fake, srv = pub
    c.repo.add_user(10, "Boss", "SUPER_ADMIN")
    c.bot.handle(msg(980, "/status"))
    assert "Your active downloads" in texts(fake)[-1]
    c.bot.handle(msg(10, "/block 980"))
    assert c.repo.get_user(980)["blocked"] and c.repo.get_user(980)["role"] == "GUEST"
    n = len(fake.sent_messages)
    c.bot.handle(msg(980, srv.url("/small.pdf")))
    assert "not authorised" in texts(fake)[n] and c.repo.list_jobs() == []
    c.bot.handle(msg(10, "/unblock 980"))
    c.bot.handle(msg(980, "/status"))
    assert "Your active downloads" in texts(fake)[-1]


def test_public_access_can_be_switched_off(pub):
    c, fake, srv = pub
    c.sm.update({"bale": {"public_access": False}})
    c.bot.handle(msg(990, srv.url("/small.pdf")))
    assert "not authorised" in texts(fake)[0] and c.repo.list_jobs() == []


def test_failures_are_reported_back_to_the_requester(tmp_path, server):
    fake = FakeBale(fail_upload=True)
    c = make_ctx(tmp_path, fake, bale={"public_access": True}, download={"auto_retry": False})
    c.sm.update({"general": {"language": "en"}})
    c.downloads.start()
    try:
        c.bot.handle(msg(1001, server.url("/small.pdf")))
        wait_texts(fake, 1)
        job = c.repo.list_jobs()[0]
        wait_status(c, job["id"], ("failed",))
        out = wait_texts(fake, 2)
        assert "Could not deliver" in out[-1] and "doc.pdf" in out[-1]
        assert not (c.cleanup.base_dir() / job["id"]).exists()
    finally:
        c.shutdown()


def test_failure_notice_still_works_in_privacy_mode(tmp_path, server):
    fake = FakeBale(fail_upload=True)
    c = make_ctx(tmp_path, fake, bale={"public_access": True}, download={"auto_retry": False}, cleanup={"privacy_mode": True})
    c.sm.update({"general": {"language": "en"}})
    c.downloads.start()
    try:
        c.bot.handle(msg(1002, server.url("/small.pdf")))
        wait_texts(fake, 1)
        job = c.repo.list_jobs()[0]
        wait_status(c, job["id"], ("failed",))
        assert "Could not deliver" in wait_texts(fake, 2)[-1]
        time.sleep(0.3)
        assert c.repo.get_job(job["id"])["url"] is None                  # still scrubbed afterwards
    finally:
        c.shutdown()


def test_private_and_invalid_links_are_refused_for_guests(tmp_path):
    fake = FakeBale()
    c = make_ctx(tmp_path, fake, allow_private=False, resolver=lambda h, p: ["93.184.216.34"], bale={"public_access": True})
    c.sm.update({"general": {"language": "en"}})
    try:
        c.bot.handle(msg(1010, "http://127.0.0.1:8080/admin http://192.168.1.1/x"))
        out = wait_texts(fake, 1)[0]
        assert out.count("❌") == 2 and c.repo.list_jobs() == []
    finally:
        c.shutdown()


def test_staff_default_is_channel_and_mode_switches_destination(pub):
    c, fake, srv = pub
    c.repo.add_user(20, "Op", "OPERATOR")
    c.bot.handle(msg(20, srv.url("/small.pdf")))
    wait_texts(fake, 1)
    wait_status(c, c.repo.list_jobs()[0]["id"], ("completed",))
    assert [s["chat_id"] for s in fake.sent] == ["@testchan"]                 # unchanged behaviour: channel
    c.bot.handle(msg(20, "/mode me"))
    assert "Mode set to: me" in texts(fake)[-1]
    c.bot.handle(msg(20, srv.url("/pic.jpg")))
    wait_texts(fake, 3)
    j = [x for x in c.repo.list_jobs() if x["filename"] == "pic.jpg"][0]
    wait_status(c, j["id"], ("completed",))
    assert [str(s["chat_id"]) for s in fake.sent][-1] == "20" and len(fake.sent) == 2
    c.bot.handle(msg(20, "/mode both"))
    c.bot.handle(msg(20, srv.url("/pic.jpg?again=1")))
    wait_texts(fake, 5)
    j = [x for x in c.repo.list_jobs() if "again" in (x["url"] or "")][0]
    wait_status(c, j["id"], ("completed",))
    assert sorted(str(s["chat_id"]) for s in fake.sent[2:]) == ["20", "@testchan"]
    c.bot.handle(msg(20, "/mode nonsense"))
    assert "Current mode" in texts(fake)[-1]
    c.bot.handle(msg(666, "/mode me"))                                          # guests: files always go to them
    assert "always sent to you" in texts(fake)[-1]


def test_confirmation_mode_applies_to_guests_too(pub):
    c, fake, srv = pub
    c.sm.update({"bale": {"require_confirmation": True}})
    c.downloads.queue.pause_queue("t")
    c.bot.handle(msg(1020, srv.url("/small.pdf")))
    out = wait_texts(fake, 1)[0]
    token = out.split("/confirm ")[1].split()[0]
    assert c.repo.list_jobs() == []
    c.bot.handle(msg(1021, f"/confirm {token}"))                                # someone else cannot confirm it
    assert c.repo.list_jobs() == []
    c.bot.handle(msg(1020, f"/confirm {token}"))
    j = c.repo.list_jobs()[0]
    assert j["meta"]["deliver_chat_id"] == 1020 and j["meta"]["no_channel"] is True


def test_guest_jobs_skip_the_approval_hold_and_ignore_channel_approval_setting(pub):
    c, fake, srv = pub
    c.sm.update({"publish": {"auto_publish": False}})        # desktop wants to approve CHANNEL posts
    c.bot.handle(msg(1030, srv.url("/small.pdf")))
    wait_texts(fake, 1)
    j = c.repo.list_jobs()[0]
    wait_status(c, j["id"], ("completed",))
    assert delivered_to(fake, 1030)


def test_default_settings_have_conservative_public_limits():
    from app.core.config import AppSettings
    s = AppSettings()
    assert s.bale.public_access is True
    assert s.security.public_max_file_mb <= 50 and 0 < s.security.public_daily_quota_mb <= 500
    assert s.security.public_max_active_jobs <= 3 and s.security.public_max_links_per_message <= 5
