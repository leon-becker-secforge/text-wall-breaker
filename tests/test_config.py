from __future__ import annotations

import pytest

from text_wall_breaker.config import Config, parse_args


def test_no_arguments_give_the_defaults():
    assert parse_args([]) == Config(
        opener=None, accent=None, log_level="info", glossary=True, mermaid=True, history=True
    )


def test_every_option_is_parsed():
    config = parse_args(
        [
            "--opener",
            "firefox --new-tab",
            "--accent",
            "#2563eb",
            "--log-level",
            "debug",
            "--no-glossary",
            "--no-mermaid",
            "--no-history",
        ]
    )
    assert config == Config(
        opener="firefox --new-tab",
        accent="#2563eb",
        log_level="debug",
        glossary=False,
        mermaid=False,
        history=False,
    )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--accent", "blue"], "'blue' is not a #rrggbb hex colour"),
        (["--log-level", "verbose"], "invalid choice: 'verbose'"),
        (["--acent", "#2563eb"], "unrecognized arguments: --acent"),
    ],
)
def test_a_bad_option_refuses_to_start(argv, message, capsys):
    with pytest.raises(SystemExit) as exit_info:
        parse_args(argv)
    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "ports"),
    [
        ([], (18650, 18659)),
        (["--share-port", "18700"], (18700, 18700)),
        (["--share-port", "1-65535"], (1, 65535)),
    ],
)
def test_share_port_takes_one_port_or_a_range(argv, ports):
    assert parse_args(argv).share_ports == ports


@pytest.mark.parametrize("value", ["0", "65536", "18659-18650", "a", "1-2-3", "-5", "18650-"])
def test_an_unusable_share_port_stops_the_start(value, capsys):
    with pytest.raises(SystemExit) as stopped:
        parse_args([f"--share-port={value}"])
    assert stopped.value.code == 2 and "--share-port" in capsys.readouterr().err


def test_no_share_switches_sharing_off():
    assert parse_args([]).share is True
    assert parse_args(["--no-share"]).share is False
