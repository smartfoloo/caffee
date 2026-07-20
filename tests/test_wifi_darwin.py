import json

import caffee.wifi.darwin as darwin

SAMPLE = {
    "SPAirPortDataType": [
        {
            "spairport_airport_interfaces": [
                {
                    "_name": "en0",
                    "spairport_current_network_information": {
                        "_name": "Wi2premium",
                        "spairport_security_mode": "spairport_security_mode_none",
                        "spairport_signal_noise": "-57 dBm / -94 dBm",
                    },
                    "spairport_airport_other_local_wireless_networks": [
                        {
                            "_name": "Wi2_free_at_STARBUCKS",
                            "spairport_security_mode": "spairport_security_mode_none",
                            "spairport_signal_noise": "-40 dBm / -90 dBm",
                        },
                        {
                            "_name": "home",
                            "spairport_security_mode": "spairport_security_mode_wpa2_personal",
                            "spairport_signal_noise": "-80 dBm / -90 dBm",
                        },
                        {
                            # weaker duplicate sighting; must not win
                            "_name": "Wi2_free_at_STARBUCKS",
                            "spairport_security_mode": "spairport_security_mode_none",
                            "spairport_signal_noise": "-88 dBm / -90 dBm",
                        },
                        {"spairport_signal_noise": "-70 dBm / -90 dBm"},  # no _name
                    ],
                },
                {"_name": "awdl0", "spairport_current_network_information": {}},
            ]
        }
    ]
}


def test_scan_parses_and_dedupes(monkeypatch):
    monkeypatch.setattr(darwin, "_run", lambda *a, **k: json.dumps(SAMPLE))
    monkeypatch.setattr(darwin, "interface", lambda: "en0")

    nets = darwin.scan()
    names = [n.ssid for n in nets]

    assert names == ["Wi2_free_at_STARBUCKS", "Wi2premium", "home"]  # strongest first
    assert nets[0].rssi == -40  # kept the stronger duplicate
    assert nets[0].is_open
    assert not nets[2].is_open


def test_scan_survives_bad_json(monkeypatch):
    monkeypatch.setattr(darwin, "_run", lambda *a, **k: "not json")
    monkeypatch.setattr(darwin, "interface", lambda: "en0")
    assert darwin.scan() == []


def test_parse_rssi():
    assert darwin._parse_rssi("-57 dBm / -94 dBm") == -57
    assert darwin._parse_rssi(None) is None
    assert darwin._parse_rssi("garbage") is None
