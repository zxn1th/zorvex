"""Music actions can be verified without controlling the user's player."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from actions import music_player as music
from core.action_loader import discover_actions
from providers.schema import budget


def test_music_is_discovered_and_dispatches_named_tracks(monkeypatch):
    monkeypatch.setattr(music.sys, "platform", "darwin")
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="playing\nTrack — Artist"))
    monkeypatch.setattr(music.subprocess, "run", run)
    registry = discover_actions(Path(music.__file__).parent, logger=lambda _: None)
    declarations = budget(registry.get_tool_declarations(), max_tools=14, max_chars=12000)
    assert {"music_player", "send_message"} <= {declaration["name"] for declaration in declarations}

    authority = Mock()
    title = 'A "quoted" track'
    result = registry.dispatch("music_player", {"action": "play", "query": title, "artist": "Artist"},
                               {"authority": authority})
    authority.check.assert_called_with(write=True, admin=True)
    assert run.call_args.args[0][-4:] == ["--", "play", title, "Artist"]
    assert result.startswith("status=done ")
    assert "<<<UNTRUSTED source=music>>>\nTrack — Artist" in result


def test_missing_library_track_opens_youtube_without_claiming_playback(monkeypatch):
    monkeypatch.setattr(music.sys, "platform", "darwin")
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    search = Mock(return_value=url)
    monkeypatch.setattr(music, "_scrape_first_video_url", search)
    run = Mock(side_effect=[SimpleNamespace(returncode=0, stdout="missing"), None])
    monkeypatch.setattr(music.subprocess, "run", run)

    result = music.music_player({"action": "play", "query": "Track", "artist": "Artist"})
    search.assert_called_once_with("Track Artist music")
    assert run.call_args.args[0] == ["/usr/bin/open", url]
    assert result.startswith("status=unverified ")


def test_youtube_link_is_validated_before_opening(monkeypatch):
    monkeypatch.setattr(music.sys, "platform", "darwin")
    run = Mock()
    monkeypatch.setattr(music.subprocess, "run", run)
    for link in ("https://youtube.com.example.org/watch?v=abcdefghijk", "https://[", "file:///tmp/music"):
        result = music.music_player({"action": "play", "query": link})
        assert result.startswith("status=failed ")
    run.assert_not_called()
