"""Play songs through the macOS Music library or open them on YouTube."""
from __future__ import annotations

import re
import subprocess
import sys
from urllib.parse import parse_qs, urlencode, urlsplit

from actions.youtube_video import _scrape_first_video_url
from core import outcome

_NAME = "music_player"
_OPERATIONS = ("play", "pause", "resume", "stop", "next", "previous")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_MUSIC = '''
on run argv
    set operation to item 1 of argv
    set titleQuery to item 2 of argv
    set artistQuery to item 3 of argv
    if operation is not "play" and application id "com.apple.Music" is not running then
        return "inactive"
    end if
    tell application id "com.apple.Music"
        set expectedTrack to ""
        set originalTrack to ""
        if operation is "play" then
            if titleQuery is "" and artistQuery is "" then
                play
            else
                if (count of library playlists) is 0 then return "missing"
                if titleQuery is "" then
                    set matches to search (first library playlist) for artistQuery only artists
                else
                    set matches to search (first library playlist) for titleQuery only names
                end if
                if matches is missing value then return "missing"
                set selectedTrack to missing value
                repeat with candidate in matches
                    if artistQuery is "" or artist of candidate contains artistQuery then
                        if selectedTrack is missing value then set selectedTrack to contents of candidate
                        if name of candidate is titleQuery then
                            set selectedTrack to contents of candidate
                            exit repeat
                        end if
                    end if
                end repeat
                if selectedTrack is missing value then return "missing"
                set expectedTrack to persistent ID of selectedTrack
                play selectedTrack
            end if
        else if operation is "resume" then
            play
        else if operation is "pause" then
            pause
            if player state is paused or player state is stopped then return "quiet"
            return "pending"
        else if operation is "stop" then
            stop
            if player state is stopped then return "quiet"
            return "pending"
        else
            if player state is not playing then return "inactive"
            set originalTrack to persistent ID of current track
            if operation is "next" then
                next track
            else
                previous track
            end if
        end if

        repeat 8 times
            if player state is playing then
                set nowPlaying to current track
                set currentID to persistent ID of nowPlaying
                if (expectedTrack is "" or expectedTrack is currentID) and originalTrack is not currentID then
                    return "playing" & linefeed & name of nowPlaying & " — " & artist of nowPlaying
                end if
            end if
            delay 0.25
        end repeat
        return "pending"
    end tell
end run
'''


def _play_youtube(query: str, artist: str, cancellation) -> str:
    if not (query or artist):
        return outcome.ask(_NAME, "Which song should I play on YouTube?")
    search = " ".join(filter(None, (query, artist)))
    if "://" in query:
        try:
            parsed = urlsplit(query)
        except ValueError:
            return outcome.failed(_NAME, "Use a valid YouTube watch link")
        host = parsed.hostname or ""
        video_id = ""
        if parsed.scheme == "https" and not parsed.username and not parsed.password:
            if host == "youtu.be":
                video_id = parsed.path.lstrip("/")
            elif host in _YOUTUBE_HOSTS and parsed.path == "/watch":
                video_id = parse_qs(parsed.query).get("v", [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            return outcome.failed(_NAME, "Use a YouTube watch link or give me the song title")
        url = "https://www.youtube.com/watch?" + urlencode({"v": video_id})
    else:
        url = _scrape_first_video_url(search + " music")
    if cancellation is not None:
        cancellation.check()
    if not url:
        return outcome.failed(_NAME, "YouTube did not return a playable video for that song")
    try:
        subprocess.run(["/usr/bin/open", url], capture_output=True, check=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return outcome.failed(_NAME, "Could not open the YouTube video in the browser")
    return outcome.unverified(_NAME, "Opened the YouTube video. Check the browser player for playback", service="YouTube")


def music_player(parameters: dict, cancellation=None) -> str:
    operation = parameters["action"]
    service = parameters.get("service", "auto")
    query = parameters.get("query", "").strip()
    artist = parameters.get("artist", "").strip()
    if sys.platform != "darwin":
        return outcome.failed(_NAME, "This music player requires macOS")
    if service == "youtube" or (service == "auto" and "://" in query):
        if operation != "play":
            return outcome.failed(_NAME, "Use the playback controls in the YouTube tab")
        return _play_youtube(query, artist, cancellation)

    try:
        if cancellation is not None:
            cancellation.check()
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", _MUSIC, "--", operation, query, artist],
            capture_output=True, text=True, check=False, timeout=12,
        )
    except subprocess.TimeoutExpired:
        return outcome.unverified(_NAME, "Music did not respond in time. Check Music and any macOS Automation prompt")
    except OSError:
        return outcome.failed(_NAME, "Could not run the macOS Music controller")
    if cancellation is not None:
        cancellation.check()
    if result.returncode:
        if "(-1743)" in result.stderr:
            if operation == "play" and service == "auto" and (query or artist):
                return _play_youtube(query, artist, cancellation)
            return outcome.failed(_NAME, "Allow Zorvex to control Music in System Settings → Privacy & Security → Automation")
        return outcome.failed(_NAME, "Music returned an error. Open Music and check that your library is available")

    status, _, track = result.stdout.strip().partition("\n")
    if status == "missing":
        if service == "auto":
            return _play_youtube(query, artist, cancellation)
        return outcome.failed(_NAME, "That song was not found in your Music library")
    if status == "inactive":
        if operation in {"pause", "stop"}:
            return outcome.done(_NAME, service="Music", state="stopped")
        return outcome.failed(_NAME, "There is no active playback in Music")
    if status == "quiet":
        return outcome.done(_NAME, service="Music", command=operation)
    if status == "playing":
        return outcome.done(_NAME, service="Music", state="playing") + "\n" + outcome.untrusted("music", track)
    if operation == "play" and service == "auto" and not (query or artist):
        return outcome.unverified(_NAME, "Music did not report playback. Ask which song to play if the library is empty")
    return outcome.unverified(_NAME, "Check the player state in Music", command=operation)


TOOL = {
    "name": _NAME,
    "description": (
        "Play audible music or control playback. Play music, a song title with an optional artist, "
        "or a YouTube watch link. The default searches the macOS Music library before opening a "
        "matching YouTube video in the browser. Use service='music' for Apple Music library only "
        "or 'youtube' for an explicit YouTube request. Pause, resume, stop, next, and previous "
        "control the Music app. YouTube playback controls are in the browser."
    ),
    "brief": "Play a song in Music or YouTube. Pause, resume, stop or skip in Music.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": list(_OPERATIONS)},
            "query": {"type": "STRING", "description": "Song title or YouTube watch link for play", "maxLength": 1024},
            "artist": {"type": "STRING", "description": "Artist if the user named one", "maxLength": 200},
            "service": {"type": "STRING", "enum": ["auto", "music", "youtube"]},
        },
        "required": ["action"],
    },
    "handler": music_player,
}
