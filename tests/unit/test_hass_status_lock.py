"""A slow Home Assistant holds up only its own sender, never the threads that set status."""

from threading import Thread
from unittest.mock import Mock

from TWCManager.Status.HASSStatus import HASSStatus

URL = "http://hass:8123/api/states/sensor.twcmanager_ABCD_amps"


def test_status_set_during_a_post_neither_waits_nor_is_lost(requests_mock):
    master = Mock()
    master.config = {}
    status = HASSStatus(master)
    status.serverIP, status.apiKey, status.msgQueue = "hass", "key", {}
    waited = []

    def setAmps(value):
        status.setStatus(b"\xab\xcd", "amps", "amps", value, "A")

    def answer(request, context):
        # The main loop reports a new value while Home Assistant is answering
        if not waited:
            loop = Thread(target=setAmps, args=(12,), daemon=True)
            loop.start()
            loop.join(1)
            waited.append(loop.is_alive())
        return {}

    requests_mock.post(URL, json=answer)
    setAmps(6)
    status.sendDueMessages()
    assert waited == [False]

    # The new value goes out on the next pass, not after resendRateInSeconds
    status.sendDueMessages()
    assert [r.json()["state"] for r in requests_mock.request_history] == [6, 12]
