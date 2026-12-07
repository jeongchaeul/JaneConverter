"""Unit tests for the thread-safe session pacer and rate-limiting coordinator."""

import threading
import time
import pytest

from janeconverter.session_pacer import (
    SessionPacer,
    PacingRule,
    extract_canonical_domain,
    pace_request,
)


def test_extract_canonical_domain():
    assert extract_canonical_domain("https://www.youtube.com/watch?v=123") == "youtube.com"
    assert extract_canonical_domain("https://youtu.be/123") == "youtube.com"
    assert extract_canonical_domain("https://m.youtube.com/watch?v=123") == "youtube.com"
    assert extract_canonical_domain("https://music.youtube.com/watch?v=123") == "youtube.com"
    assert extract_canonical_domain("ytsearch1:Jane Cerys") == "youtube.com"
    assert extract_canonical_domain("ytsearch5:Artist Title") == "youtube.com"
    assert extract_canonical_domain("scsearch1:Artist Title") == "soundcloud.com"
    assert extract_canonical_domain("https://www.instagram.com/stories/user/123") == "instagram.com"
    assert extract_canonical_domain("https://instagr.am/p/123") == "instagram.com"
    assert extract_canonical_domain("https://m.facebook.com/story.php") == "facebook.com"
    assert extract_canonical_domain("https://fb.watch/123") == "facebook.com"
    assert extract_canonical_domain("https://vm.tiktok.com/ZM...") == "tiktok.com"
    assert extract_canonical_domain("https://x.com/user/status/123") == "twitter.com"
    assert extract_canonical_domain("https://pin.it/abc") == "pinterest.com"
    assert extract_canonical_domain("https://redd.it/xyz") == "reddit.com"
    assert extract_canonical_domain("https://customcdn.example.com/audio.mp3") == "customcdn.example.com"
    assert extract_canonical_domain("") == "default"
    assert extract_canonical_domain(None) == "default"


def test_pacing_disabled_in_pytest_by_default():
    pacer = SessionPacer()
    assert pacer.is_pacing_disabled() is True
    # By default in pytest, pace returns 0.0 without waiting
    assert pacer.pace("https://youtube.com/watch?v=123") == 0.0


def test_pacer_enforces_staggered_delay_when_forced():
    test_rules = {
        "testdomain.com": PacingRule(min_interval=0.08, jitter_min=0.01, jitter_max=0.02),
        "default": PacingRule(min_interval=0.05, jitter_min=0.01, jitter_max=0.01),
    }
    pacer = SessionPacer(rules=test_rules)

    # First request: immediate execution
    t0 = time.monotonic()
    wait1 = pacer.pace("https://testdomain.com/1", force=True)
    assert wait1 == 0.0

    # Second immediate request to same domain must be staggered. The pacer
    # schedules the next slot at min_interval after the previous one and hands
    # back only the time still missing to reach it, so the returned sleep alone
    # can sit below min_interval whenever milliseconds pass between the calls.
    # Wall clock is unusable here too: Windows Sleep() is interruptible and
    # returns up to a timer tick early. What the pacer actually promises is the
    # spacing of the slots it schedules, so assert that.
    t_before2 = time.monotonic()
    wait2 = pacer.pace("https://testdomain.com/2", force=True)
    assert wait2 > 0.0
    assert (t_before2 - t0) + wait2 >= 0.08

    # Request to a DIFFERENT domain is not blocked by testdomain.com. The zero
    # wait is the whole assertion; bounding how long the bookkeeping took only
    # adds a flake surface on a preempted runner.
    wait_diff = pacer.pace("https://otherdomain.com/1", force=True)
    assert wait_diff == 0.0


def test_pacer_concurrent_threads_stagger_safely():
    test_rules = {
        "youtube.com": PacingRule(min_interval=0.05, jitter_min=0.005, jitter_max=0.01),
    }
    pacer = SessionPacer(rules=test_rules)
    wait_times = []
    lock = threading.Lock()
    # Threads must contend at the same instant. Started in a bare loop they
    # drift apart by milliseconds on a loaded runner, and a thread that enters
    # `pace` after the previous slot already elapsed is handed a compressed
    # wait, so the sorted waits stop being evenly spaced.
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        w = pacer.pace("https://youtube.com/watch?v=test", force=True)
        with lock:
            wait_times.append(w)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    t_start = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    t_total = time.monotonic() - t_start

    assert len(wait_times) == 4
    wait_times.sort()
    # First request executes immediately
    assert wait_times[0] == 0.0
    # Each subsequent concurrent request is allocated a staggered delay slot
    for idx in range(1, len(wait_times)):
        diff = wait_times[idx] - wait_times[idx - 1]
        assert diff >= 0.02
    # The batch as a whole took at least the cumulative staggered duration
    assert t_total >= 0.12


def test_pacer_aborts_immediately_when_abort_event_is_set():
    pacer = SessionPacer()
    abort_event = threading.Event()
    abort_event.set()

    with pytest.raises(KeyboardInterrupt, match="aborted by user"):
        pacer.pace("https://youtube.com/watch?v=test", abort_event=abort_event, force=True)


def test_global_pace_request_wrapper():
    # Calling global convenience function
    waited = pace_request("https://youtube.com/watch?v=123")
    assert waited == 0.0
