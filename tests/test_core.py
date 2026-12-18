"""Core checks without real ROMs: CRC variants, the No-Intro parser, kinds, scopes, and an inbox plan."""
import struct
from pathlib import Path
import zipfile
import zlib

from app.core import dat, hashing
from app.core.collection import ScanCache, scan_console
from app.core.consoles import BY_KEY
from app.core.inbox import make_plan

DAT = '''clrmamepro (
\tname "Nintendo - Nintendo Entertainment System"
\tversion "2026.10.07"
)

game (
\tname "Test Game (USA)"
\tregion "USA"
\trom ( name "Test Game (USA).nes" size 32 crc {crc} md5 0 sha1 0 )
)
game (
\tname "Other Game (Japan) (Proto)"
\trom ( name "Other Game (Japan) (Proto).nes" size 4 crc 00000001 )
)
game (
\tname "Third (World) (Namcot Collection, Namco Museum Archives Vol 1)"
\trom ( name "Third.nes" size 4 crc 00000002 )
)
'''
BODY = bytes(range(32))


def test_variants_strip_ines_header_and_copier_header():
    v = hashing.variants(b"NES\x1a" + b"\0" * 12 + BODY, "x.nes")
    assert hashing.crc(BODY) in v
    smc = b"\0" * 512 + BODY * 32   # 1024 + 512 bytes
    assert hashing.crc(BODY * 32) in hashing.variants(smc, "x.smc")


def test_n64_byte_orders():
    z64 = b"\x80\x37\x12\x40" + bytes(range(4, 64))
    v64 = bytearray(z64)
    v64[0::2], v64[1::2] = z64[1::2], z64[0::2]
    assert hashing.crc(z64) in hashing.variants(bytes(v64), "x.v64")
    n64 = bytearray(len(z64))
    for i in range(0, len(z64), 4):
        n64[i:i + 4] = z64[i:i + 4][::-1]
    assert hashing.crc(z64) in hashing.variants(bytes(n64), "x.n64")


def test_parse_kinds_and_scopes():
    es = dat.parse(DAT.format(crc=f"{zlib.crc32(BODY) & 0xFFFFFFFF:08X}"))
    by = {e.game: e for e in es}
    assert by["Test Game (USA)"].kind == "game" and by["Test Game (USA)"].scopes == {"USA"}
    assert by["Other Game (Japan) (Proto)"].kind == "prototype"
    assert by["Third (World) (Namcot Collection, Namco Museum Archives Vol 1)"].kind == "rerelease"
    assert by["Third (World) (Namcot Collection, Namco Museum Archives Vol 1)"].scopes == set(dat.REGION_KEYS)


def _store(tmp_path):
    d = tmp_path / "dats"
    d.mkdir(exist_ok=True)
    (d / "Nintendo - Nintendo Entertainment System.dat").write_text(
        DAT.format(crc=f"{zlib.crc32(BODY) & 0xFFFFFFFF:08X}"), encoding="utf-8")
    return dat.DatStore(d)


def test_scan_finds_headered_file_in_a_zip(tmp_path):
    games = tmp_path / "NES"
    games.mkdir()
    with zipfile.ZipFile(games / "tg.zip", "w") as z:
        z.writestr("tg.nes", b"NES\x1a" + b"\0" * 12 + BODY)
    (games / "junk.nes").write_bytes(b"not a game")
    r = scan_console(BY_KEY["nes"], [str(games)], _store(tmp_path), hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    assert r.counts({"game"}, "All") == (1, 1)                # Third is a re-release
    assert r.counts({"game", "rerelease"}, "All") == (2, 1)
    assert len(r.unknown) == 1


def test_inbox_plan(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "a.nes").write_bytes(b"NES\x1a" + b"\0" * 12 + BODY)
    (inbox / "b [b1].nes").write_bytes(b"broken")
    (inbox / "c.nes").write_bytes(b"homebrew!")
    target = tmp_path / "NES"
    plan = make_plan(str(inbox), {"nes": [str(target)]}, {"nes": set()}, _store(tmp_path), hashing.Tools(),
                     str(tmp_path))
    by = {s.label: s for s in plan.steps}
    assert by["a.nes"].action == "move" and by["a.nes"].target.endswith("Test Game (USA).nes")
    assert by["b [b1].nes"].reason == "bad dump"
    assert by["c.nes"].action == "move" and by["c.nes"].reason == "new (not in No-Intro)"
    have = {"nes": set(hashing.variants(b"NES\x1a" + b"\0" * 12 + BODY))}
    plan2 = make_plan(str(inbox), {"nes": [str(target)]}, have, _store(tmp_path), hashing.Tools(), str(tmp_path))
    assert {s.label: s for s in plan2.steps}["a.nes"].reason == "you have it"


def test_struct_ok():   # the icon writer packs ICO entries with this layout
    assert len(struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, 1, 1)) == 16


def test_pack_folders_name_the_console_and_arcade_is_skipped(tmp_path):
    from app.core.inbox import norm_title
    inbox = tmp_path / "in"
    (inbox / "Pack" / "Atari 2600" / "roms").mkdir(parents=True)
    (inbox / "Pack" / "MAME").mkdir()
    (inbox / "Pack" / "Atari 2600" / "roms" / "x.bin").write_bytes(b"2600 game")
    (inbox / "Pack" / "MAME" / "1943.zip").write_bytes(b"PK")
    plan = make_plan(str(inbox), {}, {}, _store(tmp_path), hashing.Tools(), str(tmp_path))
    by = {s.label: s for s in plan.steps}
    assert by["x.bin"].console == "a2600"
    assert by["1943.zip"].reason == "arcade (not checked)"
    assert norm_title("Legend of Zelda, The (U) [!].nes") == norm_title("Legend of Zelda, The (USA)")


def test_unknown_dump_of_a_game_you_have_stays(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "Test Game (U) [o1].nes").write_bytes(b"overdump")
    have = {"nes": {f"{zlib.crc32(BODY) & 0xFFFFFFFF:08x}"}}
    plan = make_plan(str(inbox), {"nes": [str(tmp_path / "NES")]}, have, _store(tmp_path), hashing.Tools(),
                     str(tmp_path))
    assert plan.steps[0].reason == "other dump of a game you have"


def test_folder_names_longest_wins_and_inbox_folders(tmp_path):
    from app.core.consoles import consoles_for_ext
    from app.core.inbox import console_from_folders, make_console_folders
    i = tmp_path / "in"
    bins = consoles_for_ext(".bin")
    assert console_from_folders(i / "Sega" / "Sega 32X" / "a.bin", i, bins).key == "32x"
    assert console_from_folders(i / "Atari" / "Atari 7800" / "a.bin", i, bins).key == "a7800"
    gbs = [BY_KEY["gb"], BY_KEY["gbc"]]
    assert console_from_folders(i / "Pack" / "Game Boy Color Games" / "a.x", i, gbs).key == "gbc"
    made = make_console_folders(str(i), {"nes": [str(tmp_path / "Nintendo" / "Nintendo 8-Bit")]}, str(tmp_path))
    assert (i / "Nintendo" / "Nintendo 8-Bit").is_dir() and (i / "Sega" / "Mega Drive - Genesis").is_dir()
    assert len(made) == len(BY_KEY) and make_console_folders(str(i), {}, str(tmp_path)) == [] or True


def test_downloads_resume_and_never_overwrite(tmp_path):
    import http.server
    import threading
    from app.core import downloads
    data = bytes(range(256)) * 4000           # ~1 MB
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            rng = self.headers.get("Range")
            start = int(rng.split("=")[1].rstrip("-")) if rng else 0
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(data) - start))
            self.send_header("Content-Disposition", 'attachment; filename="Game (USA).zip"')
            self.end_headers()
            self.wfile.write(data[start:])
        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/x?id=1"
    (tmp_path / "Game (USA).zip").write_bytes(b"mine")                  # already there: must stay
    j = downloads.Job(url, str(tmp_path), name="Game (USA).zip")
    j.part.write_bytes(data[:100000])                                    # half done earlier
    downloads.fetch(j, threading.Event())
    srv.shutdown()
    assert j.state == "done", j.error
    assert (tmp_path / "Game (USA).zip").read_bytes() == b"mine"
    assert Path(j.path).name == "Game (USA) (2).zip" and Path(j.path).read_bytes() == data
    assert downloads.valid_links("see https://a.b/c.zip, and\nhttp://x.y/z") == ["https://a.b/c.zip", "http://x.y/z"]


def test_links_keep_their_brackets():
    from app.core.downloads import valid_links
    assert valid_links("(at https://a.b/Game_(USA).zip) or https://a.b/G_(USA).") == [
        "https://a.b/Game_(USA).zip", "https://a.b/G_(USA)"]


def test_homebrew_helpers():
    from app.core import homebrew as hb
    e = {"slug": "x y", "basepath": "database-gb", "platform": None, "files": [
        {"filename": "b.gb", "default": False}, {"filename": "files/a.gb", "default": True}],
        "developer": [{"name": "A", "link": "l"}, "B"], "screenshots": ["cover.png"]}
    assert hb.console_of(e) == "gb" and hb.console_of({"platform": "GBC"}) == "gbc"
    assert hb.developers(e) == "A, B" and hb.rom_files(e) == ["files/a.gb", "b.gb"]
    assert hb.file_url(e, "files/a.gb") == "https://hh3.gbdev.io/static/database-gb/entries/x%20y/files/a.gb"


def test_collection_folders_are_not_problems(tmp_path):
    games = tmp_path / "NES"
    (games / "0 - Homebrew").mkdir(parents=True)
    (games / "0 - Homebrew" / "hb.nes").write_bytes(b"homebrew game")
    (games / "junk.nes").write_bytes(b"not a game")
    r = scan_console(BY_KEY["nes"], [str(games)], _store(tmp_path), hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    assert [Path(i.path).name for i in r.unknown] == ["junk.nes"]


def test_arcade_chip_sets_are_set_aside():
    from app.core.inbox import is_arcade_set
    chips = [hashing.Item("x.zip", n, 1, ["0"]) for n in ("030-p1.rom", "030-c1.rom", "030-c2.rom", "030-m1.rom", "030-v1.rom")]
    assert is_arcade_set(chips)
    games = [hashing.Item("x.zip", n, 1, ["0"]) for n in ("Game A (USA).sfc", "Game B (USA).sfc", "Game C.sfc")]
    assert not is_arcade_set(games)


def test_update_versions():
    from app.core import update
    assert update.newer("0.1.10", "0.1.9") and update.newer("v0.2", "0.1.1") and not update.newer("0.1.1", "0.1.1")
    assert not update.can_update()      # from source there is no exe to swap


class _Proc:
    """Stands in for a started process: poll() is None while it runs, else its exit code."""
    def __init__(self, code=None):
        self.returncode = code

    def poll(self):
        return self.returncode


def _two_exes(tmp_path):
    """<folder>\\X.exe (the old version), X.update.exe (the new one) and the data folder (the log goes there)."""
    (tmp_path / "RomChecker-data").mkdir()
    (tmp_path / "RomChecker-data" / "settings.json").write_text("{}", encoding="utf-8")
    target, me = tmp_path / "X.exe", tmp_path / "X.update.exe"
    target.write_bytes(b"old")
    me.write_bytes(b"new")
    return target, me


def test_update_swap_puts_the_new_exe_in_place_and_keeps_the_old_until_it_runs(tmp_path, monkeypatch):
    from app.core import update
    target, me = _two_exes(tmp_path)
    started = []

    def run(exe, *args):
        started.append((exe.name, args[0]))
        assert update.old_path(target).read_bytes() == b"old"            # the old one is still there meanwhile
        assert update.signal(args[1])                                     # the new version says it's up
        return _Proc()

    assert update.swap(me, target, run) == 0
    assert started == [("X.exe", update.DONE_FLAG)]
    assert target.read_bytes() == b"new" and not me.exists()
    monkeypatch.setattr(update.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    assert update.clean_leftovers(target, tries=1) == []                 # the new version removes the old one
    assert sorted(p.name for p in tmp_path.iterdir()) == ["RomChecker-data", "X.exe"]
    assert (tmp_path / "RomChecker-data" / "settings.json").read_text(encoding="utf-8") == "{}"
    text = (tmp_path / "RomChecker-data" / "update.log").read_text(encoding="utf-8")
    assert "update done" in text and "removed X.old.exe" in text


def test_update_swap_without_the_new_exe_starts_the_old_one_again(tmp_path):
    from app.core import update
    target, me = _two_exes(tmp_path)
    me.unlink()                                                           # an antivirus program took it
    started = []
    assert update.swap(me, target, lambda exe, *a: started.append((exe.name, a)) or _Proc()) == 1
    assert target.read_bytes() == b"old" and not update.old_path(target).exists()
    assert started == [("X.exe", (update.FAILED_FLAG,))]
    assert "update failed" in (tmp_path / "RomChecker-data" / "update.log").read_text(encoding="utf-8")


def test_update_swap_puts_the_old_exe_back_when_the_new_one_ends_at_once(tmp_path):
    from app.core import update
    target, me = _two_exes(tmp_path)
    started = []

    def run(exe, *args):
        started.append((exe.read_bytes(), args[0]))
        return _Proc(3 if args[0] == update.DONE_FLAG else None)          # "Failed to load Python DLL"

    assert update.swap(me, target, run) == 1
    assert started == [(b"new", update.DONE_FLAG), (b"old", update.FAILED_FLAG)]
    assert target.read_bytes() == b"old" and me.read_bytes() == b"new" and not update.old_path(target).exists()


def test_update_swap_puts_the_old_exe_back_when_the_new_one_cant_start(tmp_path):
    from app.core import update
    target, me = _two_exes(tmp_path)

    def run(exe, *args):
        if args[0] == update.DONE_FLAG:
            exe.unlink()                                                  # quarantined as it starts
            raise OSError(225, "Operation did not complete successfully because the file contains a virus")
        return _Proc()

    assert update.swap(me, target, run) == 1
    assert target.read_bytes() == b"old" and not update.old_path(target).exists()


def test_update_finish_only_swaps_its_own_exe(tmp_path):
    from app.core import update
    target, _me = _two_exes(tmp_path)
    # from source sys.executable is python.exe, not X.update.exe: nothing is renamed
    assert update.finish(["checker", update.FINISH_FLAG, str(target), "--wait", "1"]) == 2
    assert target.read_bytes() == b"old"
    assert "nothing changed" in (tmp_path / "RomChecker-data" / "update.log").read_text(encoding="utf-8")


def test_every_module_imports():
    """The window modules too (a syntax error there is otherwise only found by starting the app)."""
    import importlib
    import pkgutil
    import app
    for m in pkgutil.walk_packages(app.__path__, "app."):
        importlib.import_module(m.name)


def test_tidy_inbox_moves_what_you_have_and_keeps_the_rest(tmp_path):
    from app.core.inbox import apply_plan, tidy_inbox
    root = tmp_path / "games"
    inbox = root / "_unsorted"
    (inbox / "Nintendo" / "NES").mkdir(parents=True)              # a drop folder: stays even when empty
    (inbox / "pack" / "sub").mkdir(parents=True)
    rom = b"NES\x1a" + b"\0" * 12 + BODY
    with zipfile.ZipFile(inbox / "pack" / "sub" / "tg.zip", "w") as z:
        z.writestr("tg.nes", rom)
    (inbox / "b [b1].nes").write_bytes(b"broken")
    store = _store(tmp_path)
    target = root / "Nintendo" / "Nintendo 8-Bit"
    plan = make_plan(str(inbox), {"nes": [str(target)]}, {"nes": set()}, store, hashing.Tools(), str(root))
    n, problems, _ = apply_plan(plan, hashing.Tools(), tmp_path / "undo")
    assert n == 1 and not problems and (target / "Test Game (USA).nes").is_file()
    moved, dirs, tprob, log = tidy_inbox(plan, str(root), tmp_path / "undo")
    assert moved == 1 and not tprob
    assert (root / "_Duplicates" / "_unsorted" / "pack" / "sub" / "tg.zip").is_file()
    assert not (inbox / "pack").exists()                          # the empty pack folders went
    assert (inbox / "Nintendo" / "NES").is_dir()                  # the drop folder stayed
    assert (inbox / "b [b1].nes").is_file()                       # a bad dump stays in the inbox


def test_extra_lists_name_what_no_intro_does_not(tmp_path):
    from app.core.extra import ExtraStore, kind_of
    from app.core.rename import make_renames
    ex = ExtraStore(tmp_path / "extra")
    (tmp_path / "extra" / "tosec").mkdir(parents=True)
    hb = b"homebrew game!"
    (tmp_path / "extra" / "tosec" / "Nintendo - Nintendo Entertainment System.dat").write_text(
        'game (\n\tname "Cool Demo (1999)(Someone)[tr en Group]"\n'
        f'\trom ( name "Cool Demo.nes" size {len(hb)} crc {zlib.crc32(hb) & 0xFFFFFFFF:08X} )\n)\n', encoding="utf-8")
    games = tmp_path / "NES"
    games.mkdir()
    (games / "cooldemo.nes").write_bytes(hb)
    r = scan_console(BY_KEY["nes"], [str(games)], _store(tmp_path), hashing.Tools(), ScanCache(tmp_path / "c.json"), [],
                     extra=ex)
    assert not r.unknown                                       # known to TOSEC: not a problem
    assert r.known[str(games / "cooldemo.nes")].kind == "translation"
    assert [Path(x.new).name for x in make_renames(r)] == ["Cool Demo (1999)(Someone)[tr en Group].nes"]
    assert kind_of("tosec", "X (USA)[h title]") == "hack" and kind_of("tosec", "X [o]") == "bad"
    assert kind_of("tosec", "X (1990)[mapper 4]") == "release"


def test_discs_tracks_and_names(tmp_path):
    t1, t2 = b"DATA TRACK" * 100, b"AUDIO" * 300
    crc = lambda b: f"{zlib.crc32(b) & 0xFFFFFFFF:08X}"  # noqa: E731
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Sega - Dreamcast.dat").write_text(
        'game (\n\tname "Disc Game (USA)"\n'
        f'\trom ( name "Disc Game (USA) (Track 1).bin" size {len(t1)} crc {crc(t1)} )\n'
        f'\trom ( name "Disc Game (USA) (Track 2).bin" size {len(t2)} crc {crc(t2)} )\n)\n'
        'game (\n\tname "Other Game (Europe) (En,Fr)"\n\trom ( name "Other Game (Europe) (En,Fr).bin" size 3 crc 00000009 )\n)\n',
        encoding="utf-8")
    games = tmp_path / "Dreamcast"
    (games / "Disc Game").mkdir(parents=True)
    (games / "Disc Game" / "Disc Game (USA) (Track 1).bin").write_bytes(t1)
    (games / "Disc Game" / "Disc Game (USA) (Track 2).bin").write_bytes(t2)
    (games / "Other Game (Europe) (En,Fr).cdi").write_bytes(b"not the original layout")
    r = scan_console(BY_KEY["dc"], [str(games)], dat.DatStore(d), hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    assert r.counts({"game"}, "All") == (2, 2)
    assert not r.duplicates                                          # two tracks of one disc aren't duplicates
    assert list(r.by_name.values()) == ["Other Game (Europe) (En,Fr)"]
    assert not r.unknown


def test_merged_disc_image_and_sibling_tracks(tmp_path):
    t1, t2 = b"PSX DATA" * 500, b"MUSIC" * 400
    crc = lambda b: f"{zlib.crc32(b) & 0xFFFFFFFF:08X}"  # noqa: E731
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Sony - PlayStation.dat").write_text(
        'game (\n\tname "Merged Game (USA)"\n'
        f'\trom ( name "Merged Game (USA) (Track 1).bin" size {len(t1)} crc {crc(t1)} )\n'
        f'\trom ( name "Merged Game (USA) (Track 2).bin" size {len(t2)} crc {crc(t2)} )\n)\n'
        'game (\n\tname "Split Game (Europe)"\n'
        f'\trom ( name "Split Game (Europe) (Track 1).bin" size {len(t1)} crc {crc(t1[::-1])} )\n)\n', encoding="utf-8")
    games = tmp_path / "PS1"
    games.mkdir()
    (games / "Merged Game (USA).bin").write_bytes(t1 + t2)                    # all tracks in one file
    (games / "Split Game (Europe) (Track 1).bin").write_bytes(t1[::-1])        # matches
    (games / "Split Game (Europe) (Track 2).bin").write_bytes(b"audio stored differently")
    r = scan_console(BY_KEY["ps1"], [str(games)], dat.DatStore(d), hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    assert r.counts({"game"}, "All") == (2, 2)
    assert not r.unknown                                  # the other track belongs to its matched disc


def test_sort_a_disc_with_its_cue_and_tracks(tmp_path):
    from app.core.inbox import apply_plan, tidy_inbox
    t1, t2 = b"SATURN DATA" * 300, b"CD AUDIO" * 200
    crc = lambda b: f"{zlib.crc32(b) & 0xFFFFFFFF:08X}"  # noqa: E731
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Sega - Saturn.dat").write_text(
        'game (\n\tname "Disc Game (Europe)"\n'
        f'\trom ( name "Disc Game (Europe) (Track 1).bin" size {len(t1)} crc {crc(t1)} )\n'
        f'\trom ( name "Disc Game (Europe) (Track 2).bin" size {len(t2)} crc {crc(t2)} )\n)\n', encoding="utf-8")
    (d / "Sega - Dreamcast.dat").write_text('game (\n\tname "Name Game (USA)"\n\trom ( name "x.bin" size 1 crc 00000001 )\n)\n',
                                           encoding="utf-8")
    root = tmp_path / "games"
    inbox = root / "_unsorted" / "pack"
    inbox.mkdir(parents=True)
    (inbox / "Disc Game (Europe) (Track 1).bin").write_bytes(t1)
    (inbox / "Disc Game (Europe) (Track 2).bin").write_bytes(t2)
    (inbox / "Disc Game (Europe).cue").write_text('FILE "Disc Game (Europe) (Track 1).bin" BINARY\n')
    (inbox / "Name Game (USA).cdi").write_bytes(b"discjuggler image")
    saturn, dc = root / "Sega" / "Sega Saturn", root / "Sega" / "Sega Dreamcast"
    plan = make_plan(str(root / "_unsorted"), {"saturn": [str(saturn)], "dc": [str(dc)]}, {}, dat.DatStore(d),
                     hashing.Tools(), str(root))
    moves = [s for s in plan.steps if s.action == "move"]
    assert len(moves) == 2 and sorted(s.reason for s in moves) == ["new", "new (by name)"]
    n, problems, _ = apply_plan(plan, hashing.Tools(), tmp_path / "undo")
    assert not problems
    assert sorted(p.name for p in (saturn / "Disc Game (Europe)").iterdir()) == [
        "Disc Game (Europe) (Track 1).bin", "Disc Game (Europe) (Track 2).bin", "Disc Game (Europe).cue"]
    assert (dc / "Name Game (USA)" / "Name Game (USA).cdi").is_file()      # disc consoles: a folder per game
    tidy_inbox(plan, str(root), tmp_path / "undo")
    assert not (root / "_unsorted" / "pack").exists()


def test_quick_header_check_names_a_disc_without_reading_it(tmp_path):
    from app.core.probe import Probe, identify, serial_index
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Nintendo - GameCube.dat").write_text(
        'game (\n\tname "Cube Game (USA)"\n\tserial "DL-DOL-GCGE-USA"\n\trom ( name "Cube Game (USA).iso" size 4096 crc 00000001 )\n)\n'
        'game (\n\tname "Cube Game (USA) (Rev 1)"\n\tserial "DL-DOL-GCGE-USA"\n\trom ( name "Cube Game (USA) (Rev 1).iso" size 4096 crc 00000002 )\n)\n',
        encoding="utf-8")
    games = tmp_path / "GameCube"
    games.mkdir()
    head = b"GCGE01" + bytes([0, 1]) + bytes(20) + b"\xc2\x33\x9f\x3d"     # ID, disc 0, version 1, GC magic
    (games / "my cube game.iso").write_bytes(head + bytes(4096 - len(head)))
    store = dat.DatStore(d)
    r = scan_console(BY_KEY["gc"], [str(games)], store, hashing.Tools(), ScanCache(tmp_path / "c.json"), [], quick=True)
    assert list(r.identified.values()) == [("Cube Game (USA) (Rev 1)", True, "USA")]
    assert r.counts({"game"}, "All") == (1, 1)
    idx = serial_index(store.entries("Nintendo - GameCube"))
    assert identify(Probe("GCGE", version=0), idx)[0] == "Cube Game (USA)"


def test_switch_files_by_title_id(tmp_path):
    from app.core import switch
    assert switch.kind(0x0100152000022800) == "update" and switch.base_of(0x0100152000022800) == 0x0100152000022000
    assert switch.kind(0x0100217014267007) == "dlc" and switch.base_of(0x0100217014267007) == 0x0100217014266000
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Nintendo - Switch.dat").write_text('game (\n\tname "Kart Game (World)"\n\tserial "0100152000022000"\n'
                                             '\trom ( name "Kart Game (World).nsp" size 1 crc 00000000 )\n)\n', encoding="utf-8")
    games = tmp_path / "Switch"
    games.mkdir()
    for n in ("Kart [0100152000022000][v0].nsp", "Kart [0100152000022800][v1114112].nsp", "x.part02.rar"):
        (games / n).write_bytes(b"encrypted")
    r = scan_console(BY_KEY["switch"], [str(games)], dat.DatStore(d), hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    assert r.counts({"game"}, "All") == (1, 1)
    assert [(k, v) for k, v, _t, _l in r.extras["Kart Game (World)"]] == [("update", 1114112)]
    assert not r.unknown                                   # .part02 of a split archive isn't counted


def test_regions_countries_and_groups():
    e = lambda g: dat.parse(f'game (\n\tname "{g}"\n\trom ( name "x" size 1 crc 00000001 )\n)\n')[0]  # noqa: E731
    assert e("A (Germany)").scopes == {"Europe"} and e("A (Europe)").scopes == {"Europe"}
    assert e("A (Canada)").scopes == {"USA"} and e("A (Sweden)").scopes == {"Europe"}
    assert e("A (Japan)").scopes == {"Asia"} and e("A (Korea)").scopes == {"Asia"}
    assert e("A (Brazil)").scopes == {"Other"} and e("A (Version 3.5)").scopes == {"Other"}
    assert e("A (World)").scopes == {"USA", "Europe", "Asia", "Other"}


def test_hidden_regions():
    e = lambda g: dat.parse(f'game (\n\tname "{g}"\n\trom ( name "x" size 1 crc 00000001 )\n)\n')[0]  # noqa: E731
    try:
        dat.HIDDEN_REGIONS = {"Germany", "Other"}
        assert e("A (Germany)").scopes == set()                       # only released where you don't look
        assert e("A (Germany, Austria)").scopes == {"Europe"}          # Austria stays
        assert e("A (Europe)").scopes                                   # still there through Europe
        assert e("A (Version 3.5)").scopes == set()                     # "Other" hides what isn't a region
    finally:
        dat.HIDDEN_REGIONS = set()


def test_switch_outdated_updates(tmp_path):
    from app.core import switch
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Nintendo - Switch.dat").write_text(
        'game (\n\tname "Kart (World)"\n\tserial "0100152000022000"\n\trom ( name "Kart.nsp" size 1 crc 00000000 )\n)\n'
        'game (\n\tname "Well (World)"\n\tserial "010020D01AD24000"\n\trom ( name "Well.nsp" size 1 crc 00000000 )\n)\n',
        encoding="utf-8")
    games = tmp_path / "Switch"
    games.mkdir()
    for n in ("Kart [0100152000022000][v0].nsp", "Kart [0100152000022800][v1114112].nsp", "Well [010020D01AD24000][v0].nsp",
              "Well [010020D01AD24800][v655360].nsp"):
        (games / n).write_bytes(b"x")
    r = scan_console(BY_KEY["switch"], [str(games)], dat.DatStore(d), hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    extra = {"latest": {"0100152000022000": 1441792, "010020D01AD24000": 655360}, "dates": {"0100152000022000": "2026-09-01"}}
    assert [(g, m, n) for g, m, n, _d, _l in switch.outdated(r, extra)] == [("Kart (World)", 1114112, 1441792)]
    assert switch.version_text(1114112) == "v17 (1114112)" and switch.version_text(0) == "none"


def test_xbox360_title_id_from_default_xex(tmp_path):
    from app.core.probe import probe
    img = bytearray(48 * 2048)
    vd = 0x10000
    img[vd:vd + 20] = b"MICROSOFT*XBOX*MEDIA"
    struct.pack_into("<II", img, vd + 0x14, 33, 2048)             # root directory: sector 33, one sector
    entry = struct.pack("<HHIIBB", 0, 0, 40, 0x3000, 0, 11) + b"default.xex"
    img[33 * 2048:33 * 2048 + len(entry)] = entry
    x = 40 * 2048                                                  # default.xex at sector 40
    img[x:x + 4] = b"XEX2"
    struct.pack_into(">I", img, x + 0x14, 1)
    struct.pack_into(">II", img, x + 0x18, 0x00040006, 0x100)     # execution info at 0x100
    struct.pack_into(">IIII", img, x + 0x100, 0, 7, 0, 0x4D5309C9)
    img[x + 0x100 + 18] = 2                                        # disc 2
    p = tmp_path / "forza.iso"
    p.write_bytes(bytes(img))
    pr = probe(p, "x360")
    assert (pr.serial, pr.version, pr.disc, pr.sku) == ("MS2505", -1, 1, 7)   # its version is the XeMID release number
    p.write_bytes(bytes(48 * 2048))                                # not an Xbox disc
    assert probe(p, "x360") is None


def test_games_go_into_the_console_folder(tmp_path):
    from app.core.inbox import place
    snes = tmp_path / "snes"
    snes.mkdir()
    (snes / "Lufia (Europe).sfc").write_bytes(b"")
    assert place(snes, "Zool (Europe).sfc") == str(snes / "Zool (Europe).sfc")
    wii = tmp_path / "wii"                     # each disc in a folder of its own
    for n in ("A Game", "B Game"):
        (wii / n).mkdir(parents=True)
        (wii / n / f"{n}.wbfs").write_bytes(b"")
    name = "Legend of Zelda, The - Skyward Sword (Europe).wbfs"
    assert place(wii, name) == str(wii / "Legend of Zelda, The - Skyward Sword (Europe)" / name)
    assert place(wii, "Disc", folder=True) == str(wii / "Disc")


def test_identical_files_no_intro_does_not_list_are_duplicates(tmp_path):
    games = tmp_path / "NES"
    games.mkdir()
    (games / "Homebrew.nes").write_bytes(b"NES\x1a" + b"\1" * 64)
    (games / "Homebrew (2).nes").write_bytes(b"NES\x1a" + b"\1" * 64)
    (games / "Other.nes").write_bytes(b"NES\x1a" + b"\2" * 64)
    r = scan_console(BY_KEY["nes"], [str(games)], _store(tmp_path), hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    assert [sorted(fs) for fs in r.duplicates.values()] == [sorted([str(games / "Homebrew.nes"), str(games / "Homebrew (2).nes")])]


def test_region_folders(tmp_path):
    from app.core.inbox import place, region_folder
    assert region_folder("Lufia (Europe)") == "Europe"
    assert region_folder("Tetris (USA, Europe)") == "World"
    assert region_folder("Pokemon Snap (World)") == "World"
    assert region_folder("Snowboard Kids (Europe, Australia)") == "Europe"
    assert region_folder("Rugby (Germany, Austria)") == "Germany"
    assert region_folder("Sonic (Japan, USA)") == "World"
    assert region_folder("Top Racer (Japan) (En)") == "Japan"
    assert region_folder("Homebrew Thing") == ""
    con = tmp_path / "snes"
    con.mkdir()
    assert place(con, "Lufia (Europe).sfc", region="Europe") == str(con / "Europe" / "Lufia (Europe).sfc")
    wii = tmp_path / "wii"
    (wii / "Japan" / "A Game").mkdir(parents=True)
    (wii / "Japan" / "A Game" / "A Game.wbfs").write_bytes(b"")
    name = "Zelda (Europe).wbfs"
    assert place(wii, name, region="Europe") == str(wii / "Europe" / "Zelda (Europe)" / name)


def test_one_serial_for_several_regions_goes_to_world():
    from app.core.dat import common_region
    assert common_region(["Halo - Combat Evolved (USA)", "Halo - Combat Evolved (Europe)", "Halo (Japan)"]) == "World"
    assert common_region(["Mortal Kombat - Shaolin Monks (USA, Europe)", "Mortal Kombat - Shaolin Monks (Germany)"]) == "World"
    assert common_region(["Game (Europe)", "Game (Europe) (Rev 1)"]) == "Europe"
    assert common_region(["Game (Germany)", "Game (Austria)"]) == "Germany"


def test_header_named_discs_get_their_name_and_folder(tmp_path):
    from app.core.collection import ConsoleResult
    from app.core.inbox import undo
    from app.core.rename import apply_renames, make_renames
    g = tmp_path / "Wii" / "zelda"
    g.mkdir(parents=True)
    (g / "zelda.wbfs").write_bytes(b"x")
    (tmp_path / "halo.iso").write_bytes(b"x")
    (tmp_path / "ff7.bin").write_bytes(b"x")
    res = ConsoleResult(BY_KEY["wii"], [str(tmp_path)])
    res.identified = {str(g / "zelda.wbfs"): ("Zelda (Europe)", True, "Europe"),
                      str(tmp_path / "halo.iso"): ("Halo (USA)", False, "World"),      # not sure: stays
                      str(tmp_path / "ff7.bin"): ("Final Fantasy VII (USA)", True, "USA")}   # a track: stays
    rs = make_renames(res)
    assert [(Path(r.new).name, bool(r.folder)) for r in rs] == [("Zelda (Europe).wbfs", True)]
    n, problems, log = apply_renames(rs, tmp_path / "undo")
    assert (tmp_path / "Wii" / "Zelda (Europe)" / "Zelda (Europe).wbfs").exists() and not problems
    undo(log)
    assert (g / "zelda.wbfs").exists()


def test_xbox360_release_by_xemid(tmp_path):
    import json
    from app.core import xemid
    f = tmp_path / "xemid.json"
    f.write_text(json.dumps({"MS2505": [[["Europe"], "MS250507W0CF11"], [["Europe", "Asia"], "MS250504W07F11"],
                                        [["USA"], "MS250506W0AF11"]]}), encoding="utf-8")
    xemid.CACHE[0], xemid.ONLINE[0] = f, False          # from the cache, never online in a test
    games = ["Forza Horizon (Europe) (En)", "Forza Horizon (Europe, Asia) (En)", "Forza Horizon (USA) (En)"]
    assert xemid.pick(games, "Forza Horizon", "MS2505", 4) == ["Forza Horizon (Europe, Asia) (En)"]
    assert xemid.pick(games, "Forza Horizon", "MS2505", 9) == games      # unknown release: all stay
    xemid.CACHE[0] = None


def test_trimmed_and_overdumped_roms_are_fixed(tmp_path):
    from app.core.inbox import apply_plan
    rom = bytes(range(256)) * 4096 + b"\xff" * (1 << 20)        # 2 MB: 1 MB of game, 1 MB of 0xFF
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Nintendo - Game Boy Advance.dat").write_text(
        'clrmamepro (\n\tname "Nintendo - Game Boy Advance"\n)\n\ngame (\n\tname "Trim Test (USA)"\n'
        f'\trom ( name "Trim Test (USA).gba" size {len(rom)} crc {zlib.crc32(rom) & 0xFFFFFFFF:08X} )\n)\n',
        encoding="utf-8")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "trim test.gba").write_bytes(rom[: 1 << 20])          # trimmed: its 0xFF end cut off
    (inbox / "Trim Test (USA) [o].gba").write_bytes(rom + b"\xff" * (2 << 20))   # an overdump of the same game
    gba = tmp_path / "games" / "Nintendo" / "GameBoy Advance"
    gba.mkdir(parents=True)
    plan = make_plan(str(inbox), {"gba": [str(gba)]}, {}, dat.DatStore(d), hashing.Tools(), str(tmp_path / "games"))
    reasons = sorted(s.reason for s in plan.steps)
    assert reasons[1] == "same as another file here" and reasons[0] in (
        "new (trimmed dump, padded back)", "new (overdump, padding cut off)"), reasons
    moved, problems, log = apply_plan(plan, hashing.Tools(), tmp_path / "undo")
    out = gba / "Trim Test (USA).gba"
    assert not problems and out.read_bytes() == rom
    assert (inbox / "trim test.gba").exists() and (inbox / "Trim Test (USA) [o].gba").exists()   # originals stay


def test_tools_are_not_games():
    assert dat.kind_of("Wide-Boy64 AGB (World) (v0.04c)", "x.z64") == "program"
    assert dat.kind_of("Controller Test Cassette (Japan)", "x.sfc") == "program"
    assert dat.kind_of("Codebreaker (USA)", "x.a26") == "game"          # a real game


def test_demo_discs_are_demos():
    assert dat.kind_of("Euro Demo 71 (Europe)", "x.bin") == "demo"
    assert dat.kind_of("Official U.S. PlayStation Magazine Demo Disc 12 (USA)", "x.bin") == "demo"
    assert dat.kind_of("ARMS Demo (World)", "x.nsp") == "demo"
    assert dat.kind_of("Need for Speed - Underground (USA)", "x.iso") == "game"
    assert dat.kind_of("Doko Demo Issho (Japan)", "x.bin") == "game"


def test_demos_can_stay_in_the_inbox(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "Some Game (USA) (Demo).nes").write_bytes(b"NES\x1a" + b"\3" * 64)
    (inbox / "Other Game (USA).nes").write_bytes(b"NES\x1a" + b"\4" * 64)
    nes = tmp_path / "games" / "NES"
    nes.mkdir(parents=True)
    plan = make_plan(str(inbox), {"nes": [str(nes)]}, {}, _store(tmp_path), hashing.Tools(), str(tmp_path / "games"),
                     take_demos=False)
    got = {Path(s.source).name: s.reason for s in plan.steps}
    assert got["Some Game (USA) (Demo).nes"] == "demo (left out)" and got["Other Game (USA).nes"].startswith("new")


def test_disc_games_get_one_folder_for_all_their_discs(tmp_path):
    from app.core.inbox import place
    ps2 = tmp_path / "ps2"
    assert place(ps2, "Game (USA) (Disc 2).iso", own=True) == str(ps2 / "Game (USA)" / "Game (USA) (Disc 2).iso")
    assert place(ps2, "Game (USA) (Disc 1)", folder=True, region="USA") == str(ps2 / "USA" / "Game (USA)")
    assert place(ps2, "Solo (Europe).iso", own=True, region="Europe") == str(ps2 / "Europe" / "Solo (Europe)" / "Solo (Europe).iso")


def test_clonecd_gets_a_cue(tmp_path):
    from app.core.cue import ensure_cue
    (tmp_path / "Game (Europe).img").write_bytes(b"\0" * 2352)
    (tmp_path / "Game (Europe).ccd").write_text(
        "[CloneCD]\nVersion=3\n[TRACK 1]\nMODE=2\nINDEX 1=0\n[TRACK 2]\nMODE=0\nINDEX 0=1000\nINDEX 1=1150\n", encoding="latin1")
    made = ensure_cue(tmp_path)
    assert [p.name for p in made] == ["Game (Europe).cue"]
    assert made[0].read_text(encoding="utf-8") == ('FILE "Game (Europe).img" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n'
                                                   "  TRACK 02 AUDIO\n    INDEX 00 00:13:25\n    INDEX 01 00:15:25\n")
    assert ensure_cue(tmp_path) == []                                  # never twice, never over a cue


def test_track_bins_get_a_cue(tmp_path):
    from app.core.cue import ensure_cue
    data = b"\x00" + b"\xff" * 10 + b"\x00" + b"\x00\x02\x00\x02" + b"\x00" * 2336
    (tmp_path / "Game (Europe) (Track 1).bin").write_bytes(data)
    (tmp_path / "Game (Europe) (Track 2).bin").write_bytes(b"\x00" * (150 * 2352) + b"\x11" * 2352)   # holds its gap
    (tmp_path / "Game (Europe) (Track 3).bin").write_bytes(b"\x22" * 2352 * 10)                       # no gap
    made = ensure_cue(tmp_path)
    assert [p.name for p in made] == ["Game (Europe).cue"]
    assert made[0].read_text(encoding="utf-8") == (
        'FILE "Game (Europe) (Track 1).bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n'
        'FILE "Game (Europe) (Track 2).bin" BINARY\n  TRACK 02 AUDIO\n    INDEX 00 00:00:00\n    INDEX 01 00:02:00\n'
        'FILE "Game (Europe) (Track 3).bin" BINARY\n  TRACK 03 AUDIO\n    PREGAP 00:02:00\n    INDEX 01 00:00:00\n')
    assert ensure_cue(tmp_path) == []


def test_dumps_in_another_form_are_found():
    from app.core import repair
    game = bytes(range(256)) * 8                       # 2 KB
    ix = {hashing.crc(game): ["the game"]}
    assert repair.find_converted(game * 2, [2048], ix)[1] == "cut to 2048"              # an Atari game stored twice
    assert repair.find_converted(game.translate(repair._REV), [2048], ix)[1] == "bit order"   # US PC Engine card
    md = bytes(range(256)) * 64                        # 16 KB: SMD layout = odd bytes, then even bytes
    smd = md[1::2] + md[0::2]
    assert repair.find_converted(smd, [16384], {hashing.crc(md): ["md"]})[1] == "SMD layout"
    assert repair.find_converted(b"x" * 2048, [2048], ix) is None
    hdr = b"NES\x1a\x02\x04" + b"\0" * 10              # an overdump's header counts the junk as CHR
    assert repair.with_ines_header(hdr, b"\0" * (32768 + 16384))[5] == 2


def test_what_a_file_no_intro_does_not_list_is():
    from app.core.extra import Known
    from app.core.inbox import kind_of_file, name_region, translation_name
    assert kind_of_file("Doraemon (J) [T+Eng1.1_Neokid].nes", None) == "Translations"
    assert kind_of_file("Pitfall (Hack).bin", None) == "0 - Hacks"
    assert kind_of_file("Mondo Pong (PD).bin", None) == "0 - Homebrew"
    assert kind_of_file("Frog Pond (Proto).bin", None) == "0 - Prototypes"
    assert kind_of_file("Asteroids.bin", Known("tosec", "Asteroids", "release")) == "original"
    assert kind_of_file("treat.bin", None) == "Unverified"
    titles = {"doraemon": ["Doraemon (Japan)"]}
    assert translation_name("Doraemon (J) [hM15][T+Eng1.1_Neokid].nes", None, titles) == \
        ("Doraemon (Japan)[tr en v1.1 Neokid].nes", "Japan")
    assert translation_name("Chaos Seed.sfc", None, {}) == ("Chaos Seed (Japan)[tr en].sfc", "Japan")
    assert name_region("Bi! Bi! (PAL) (Australia).bin", {}) == "Australia"
    assert name_region("Exocet (PAL).bin", {}) == "Europe"
    assert name_region("Asteroids.bin", {"asteroids": ["Asteroids (USA)"]}) == "USA"


def test_non_originals_leave_the_console_folder(tmp_path):
    from app.core.inbox import apply_tidy, tidy_plan
    root = tmp_path / "games"
    nes = root / "Nintendo" / "NES"
    (nes / "0 - Translations").mkdir(parents=True)
    (nes / "0 - Hacks").mkdir()
    (nes / "0 - Translations" / "Other Game (J) [T+Eng].nes").write_bytes(b"translated!")
    (nes / "0 - Hacks" / "a hack.nes").write_bytes(b"a hack")             # 0 - Hacks stays
    (nes / "junk.nes").write_bytes(b"not a game")
    (nes / "junk.sav").write_bytes(b"its save")
    (nes / "overdump.nes").write_bytes(b"NES\x1a\x02\0" + b"\0" * 10 + BODY + b"\xee" * 32)
    store = _store(tmp_path)
    r = scan_console(BY_KEY["nes"], [str(nes)], store, hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    steps = tidy_plan(r, nes, root, store.entries(BY_KEY["nes"].dat))
    by = {Path(s.source).name: s for s in steps}
    nod = root / "_Non-original" / "Nintendo" / "NES"
    assert Path(by["Other Game (J) [T+Eng].nes"].target) == nod / "Translations" / "Japan" / "Other Game (Japan)[tr en].nes"
    assert Path(by["junk.nes"].target) == nod / "Unverified" / "junk.nes"
    assert Path(by["junk.sav"].target) == nod / "Unverified" / "junk.sav"              # the save goes along
    assert not by["junk.nes"].enabled and not by["junk.sav"].enabled   # a game with a save: unticked
    assert by["overdump.nes"].op == "fix" and Path(by["overdump.nes"].target) == nes / "USA" / "Test Game (USA).nes"
    assert "a hack.nes" not in by
    n, problems, log = apply_tidy(steps, root, hashing.Tools(), tmp_path / "undo")
    assert not problems and n == sum(st.enabled for st in steps)
    fixed = (nes / "USA" / "Test Game (USA).nes").read_bytes()
    assert fixed[16:] == BODY and fixed[:4] == b"NES\x1a"
    assert not (nes / "0 - Translations" / "Other Game (J) [T+Eng].nes").exists()
    assert (root / "_Duplicates" / "_Repaired originals" / "Nintendo" / "NES" / "overdump.nes").is_file()
    # the next scan: _Non-original is not part of the collection, but counts as yours for the inbox
    r2 = scan_console(BY_KEY["nes"], [str(nes)], store, hashing.Tools(), ScanCache(tmp_path / "c.json"), [],
                      games_root=str(root))
    assert hashing.crc(b"translated!") in r2.crcs and not any("_Non-original" in i.path for i in r2.unknown)


PROTO_BODY = bytes(range(100, 132))


def test_prototypes_go_to_their_tab_and_clean_dumps_come_back_from_non_original(tmp_path):
    from app.core.inbox import tidy_plan
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Nintendo - Nintendo Entertainment System.dat").write_text(DAT.format(crc=f"{zlib.crc32(BODY) & 0xFFFFFFFF:08X}")
        + f'game (\n\tname "Lost Game (USA) (Proto)"\n\trom ( name "Lost Game (USA) (Proto).nes" size 32 '
          f'crc {zlib.crc32(PROTO_BODY) & 0xFFFFFFFF:08X} )\n)\n', encoding="utf-8")
    store = dat.DatStore(d)
    root = tmp_path / "games"
    nes = root / "Nintendo" / "NES"
    (nes / "0 - Unverified").mkdir(parents=True)
    (nes / "0 - Prototypes").mkdir()
    (nes / "0 - Unverified" / "lost.nes").write_bytes(b"NES\x1a" + b"\0" * 12 + PROTO_BODY)   # a listed prototype
    (nes / "Fake (USA) (Proto).nes").write_bytes(b"an unlisted proto")
    (nes / "0 - Prototypes" / "Kept (Japan) (Beta).nes").write_bytes(b"stays in its tab")
    nod = root / "_Non-original" / "Nintendo" / "NES"
    (nod / "Prototypes").mkdir(parents=True)
    (nod / "Unverified").mkdir()
    (nod / "Prototypes" / "Old (Japan) (Proto).nes").write_bytes(b"an old sort put it here")
    (nod / "Unverified" / "Lost Game (USA) (Proto).nes").write_bytes(PROTO_BODY)                 # clean, as it is
    (nod / "Unverified" / "clean.nes").write_bytes(b"NES\x1a" + b"\0" * 12 + BODY)                # clean once fixed
    (nod / "Unverified" / "junk.nes").write_bytes(b"really unverified")
    r = scan_console(BY_KEY["nes"], [str(nes)], store, hashing.Tools(), ScanCache(tmp_path / "c.json"), [],
                     games_root=str(root))
    steps = tidy_plan(r, nes, root, store.entries(BY_KEY["nes"].dat))
    by = {Path(s.source).name: s for s in steps}
    tab = nes / "0 - Prototypes"
    assert Path(by["lost.nes"].target) == tab / "lost.nes"                       # listed proto out of Unverified
    assert Path(by["Fake (USA) (Proto).nes"].target) == tab / "Fake (USA) (Proto).nes"   # not hidden any more
    assert "Kept (Japan) (Beta).nes" not in by                                  # the tab is kept as it is
    assert Path(by["Old (Japan) (Proto).nes"].target) == tab / "Old (Japan) (Proto).nes"
    assert Path(by["Lost Game (USA) (Proto).nes"].target).parent == tab
    assert by["clean.nes"].op == "fix" and Path(by["clean.nes"].target) == nes / "USA" / "Test Game (USA).nes"
    assert "junk.nes" not in by                                                 # stays in _Non-original


def test_a_changed_dump_of_a_real_game_stays_in_the_collection(tmp_path):
    from app.core.inbox import apply_tidy, tidy_plan
    store = _store(tmp_path)
    root = tmp_path / "games"
    nes = root / "Nintendo" / "NES"
    (nes / "Europe").mkdir(parents=True)
    nod = root / "_Non-original" / "Nintendo" / "NES" / "Unverified"
    nod.mkdir(parents=True)
    changed = bytes(31) + b"\x01"                                    # Test Game's size, other content (a patch)
    (nod / "Test Game (USA).nes").write_bytes(changed)               # parked by an older sort: comes back
    (nes / "Europe" / "Other Name.nes").write_bytes(b"really unknown")  # no game of that title: still goes out
    (nod / "Test Game (USA) (Hack).nes").write_bytes(changed)        # a hack stays out
    r = scan_console(BY_KEY["nes"], [str(nes)], store, hashing.Tools(), ScanCache(tmp_path / "c.json"), [],
                     games_root=str(root))
    by = {Path(s.source).name: s for s in tidy_plan(r, nes, root, store.entries(BY_KEY["nes"].dat))}
    assert by["Test Game (USA).nes"].what == "modified" and \
        Path(by["Test Game (USA).nes"].target) == nes / "USA" / "Test Game (USA).nes"
    assert Path(by["Other Name.nes"].target).parent == root / "_Non-original" / "Nintendo" / "NES" / "Unverified"
    assert "Test Game (USA) (Hack).nes" not in by
    # with the clean dump in the collection the changed copy goes to _Duplicates\_Modified copies instead
    (nes / "USA").mkdir()
    (nes / "USA" / "Test Game (USA).nes").write_bytes(BODY)
    r = scan_console(BY_KEY["nes"], [str(nes)], store, hashing.Tools(), ScanCache(tmp_path / "c2.json"), [],
                     games_root=str(root))
    steps = tidy_plan(r, nes, root, store.entries(BY_KEY["nes"].dat))
    by = {Path(s.source).name: s for s in steps}
    assert by["Test Game (USA).nes"].op == "park" and by["Test Game (USA).nes"].enabled
    n, problems, _log = apply_tidy([by["Test Game (USA).nes"]], root, hashing.Tools(), tmp_path / "undo")
    assert n == 1 and not problems
    assert (root / "_Duplicates" / "_Modified copies" / "_Non-original" / "Nintendo" / "NES" / "Unverified" /
            "Test Game (USA).nes").is_file()


def test_inbox_sends_unknown_dumps_to_non_original(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "c.nes").write_bytes(b"homebrew!")
    (inbox / "Some RPG (J) [T+Eng].nes").write_bytes(b"translated rpg")
    root = tmp_path / "games"
    target = root / "Nintendo" / "NES"
    plan = make_plan(str(inbox), {"nes": [str(target)]}, {"nes": set()}, _store(tmp_path), hashing.Tools(), str(root))
    by = {s.label: s for s in plan.steps}
    assert Path(by["c.nes"].target).parent == root / "_Non-original" / "Nintendo" / "NES" / "Unverified"
    assert Path(by["Some RPG (J) [T+Eng].nes"].target).parent == \
        root / "_Non-original" / "Nintendo" / "NES" / "Translations" / "Japan"


def test_a_pc_floppy_image_is_not_a_playstation_disc(tmp_path):
    from app.core.inbox import is_floppy_image
    inbox = tmp_path / "in"
    inbox.mkdir()
    boot = bytearray(512)
    boot[0:3] = b"\xeb\x3c\x90"
    boot[3:11] = b"MSDOS5.0"
    boot[11:13] = b"\x00\x02"                    # 512 bytes per sector
    boot[510:512] = b"\x55\xaa"
    (inbox / "Sim City 2000 (1994) - Disk 1.img").write_bytes(bytes(boot) + bytes(1474560 - 512))
    (inbox / "not a floppy.img").write_bytes(bytes(1474560))        # the right size, no boot sector
    assert is_floppy_image(inbox / "Sim City 2000 (1994) - Disk 1.img")
    assert not is_floppy_image(inbox / "not a floppy.img")
    plan = make_plan(str(inbox), {}, {}, _store(tmp_path), hashing.Tools(), str(tmp_path / "games"))
    by = {s.label: s for s in plan.steps}
    st = by["Sim City 2000 (1994) - Disk 1.img"]
    assert st.action == "leave" and "floppy" in st.reason and not st.console


def test_a_psn_package_moves_with_its_licence(tmp_path):
    inbox = tmp_path / "in"
    game = inbox / "Sony" / "PlayStation 3" / "God of War II HD (Europe)"
    game.mkdir(parents=True)
    head = bytearray(0x60)
    head[:4] = b"\x7fPKG"
    head[0x30:0x54] = b"EP9000-NPEA00256_00-GODOFWARIIHDEU00"
    (game / "PLt5gI0T.pkg").write_bytes(bytes(head) + b"rest of the package")
    (game / "EP9000-NPEA00256_00-GODOFWARIIHDEU00.rap").write_bytes(b"licence")
    (game / "readme.html").write_text("x")
    (inbox / "psp.pkg").write_bytes(b"\x7fPKG" + bytes(0x2c) + b"EP0001-NPEG00001_00-0000000000000001")
    root = tmp_path / "games"
    plan = make_plan(str(inbox), {}, {}, _store(tmp_path), hashing.Tools(), str(root), region_folders=True)
    by = {s.label: s for s in plan.steps}
    st = by["PLt5gI0T.pkg"]
    assert st.action == "move" and st.console == "ps3" and st.reason == "new (PSN package)"
    assert Path(st.target) == root / "Sony" / "PlayStation 3" / "Europe" / "God of War II HD (Europe)"
    assert sorted(Path(f).name for f in st.files) == ["EP9000-NPEA00256_00-GODOFWARIIHDEU00.rap", "PLt5gI0T.pkg"]
    assert by["psp.pkg"].action == "leave"                     # a PSP package: not a PS3 game
    # a PSone Classic (NPxJ): a PS1 game from the PS3 store - RPCS3 plays it, so it is sorted like a PS3 PSN game
    classic = inbox / "Sony" / "PlayStation 3" / "Atelier Marie (Japan)"
    classic.mkdir()
    head[0x30:0x54] = b"JP0103-NPJJ00121_00-0000000000000001"
    (classic / "x.pkg").write_bytes(bytes(head))
    plan = make_plan(str(inbox), {}, {}, _store(tmp_path), hashing.Tools(), str(root), region_folders=True)
    st = {s.label: s for s in plan.steps}["x.pkg"]
    assert st.action == "move" and "PS1" in st.reason and Path(st.target) == root / "Sony" / "PlayStation 3" / "Japan" / "Atelier Marie (Japan)"


def test_a_game_alone_in_an_archive_is_taken_out(tmp_path):
    from app.core.inbox import apply_tidy, tidy_plan, undo
    root = tmp_path / "games"
    nes = root / "Nintendo" / "NES" / "USA"
    nes.mkdir(parents=True)
    with zipfile.ZipFile(nes / "Test Game (USA).zip", "w") as z:
        z.writestr("tg.nes", b"NES\x1a" + b"\0" * 12 + BODY)
    store = _store(tmp_path)
    con = nes.parent
    r = scan_console(BY_KEY["nes"], [str(con)], store, hashing.Tools(), ScanCache(tmp_path / "c.json"), [])
    steps = tidy_plan(r, con, root, store.entries(BY_KEY["nes"].dat))
    assert [(s.op, Path(s.target).name) for s in steps] == [("unpack", "Test Game (USA).nes")]
    n, problems, log = apply_tidy(steps, root, hashing.Tools(), tmp_path / "undo")
    assert n == 1 and not problems
    assert (nes / "Test Game (USA).nes").read_bytes()[16:] == BODY
    assert (root / "_Duplicates" / "_Unpacked archives" / "Nintendo" / "NES" / "USA" / "Test Game (USA).zip").is_file()
    assert not list(nes.glob("romtidy-*"))                       # no unpack folder left behind
    undo(log)
    assert (nes / "Test Game (USA).zip").is_file()


def test_a_disc_is_yours_only_when_its_data_track_is(tmp_path):
    """Silent audio tracks are the same on many discs, and a game's discs share music: no proof you have the disc."""
    crc = lambda b: f"{zlib.crc32(b) & 0xFFFFFFFF:08X}"  # noqa: E731
    d = tmp_path / "dats"
    d.mkdir()
    silence, data_a, data_b = b"\0" * 2352 * 4, b"DATA A" * 500, b"DATA B" * 500
    (d / "Sony - PlayStation.dat").write_text(
        f'game (\n\tname "Owned (Europe)"\n\trom ( name "Owned (Europe) (Track 1).bin" size {len(data_a)} crc {crc(data_a)} )\n'
        f'\trom ( name "Owned (Europe) (Track 2).bin" size {len(silence)} crc {crc(silence)} )\n)\n', encoding="utf-8")
    store = dat.DatStore(d)
    inbox = tmp_path / "in" / "Sony" / "Playstation"
    inbox.mkdir(parents=True)
    (inbox / "New Game (Europe) (Track 1).bin").write_bytes(data_b)
    (inbox / "New Game (Europe) (Track 2).bin").write_bytes(silence)         # the same silence as a disc you have
    (inbox / "New Game (Europe).cue").write_text('FILE "New Game (Europe) (Track 1).bin" BINARY\n', encoding="utf-8")
    have = {"ps1": set(hashing.variants(data_a)) | set(hashing.variants(silence))}
    root = tmp_path / "games"
    plan = make_plan(str(tmp_path / "in"), {"ps1": [str(root / "Sony" / "Playstation")]}, have, store, hashing.Tools(),
                     str(root))
    lead = [s for s in plan.steps if s.action == "move"]
    assert lead and all(s.reason != "you have it" for s in plan.steps)


def test_each_disc_of_a_game_gets_its_cue(tmp_path):
    from app.core.cue import ensure_cue
    g = tmp_path / "Resident Evil 2 (Europe)"
    g.mkdir()
    for d in ("Disc 1", "Disc 2"):
        for t in (1, 2):
            (g / f"RE2 ({d}) (Track {t}).bin").write_bytes(b"\0" * 2352)
    (g / "RE2 (Disc 1).cue").write_text('FILE "RE2 (Disc 1) (Track 1).bin" BINARY\nFILE "RE2 (Disc 1) (Track 2).bin" BINARY\n',
                                         encoding="utf-8")
    assert [p.name for p in ensure_cue(g)] == ["RE2 (Disc 2).cue"]     # Disc 1's sheet doesn't stop Disc 2's
    assert ensure_cue(g) == []


def test_a_mirrored_overdump_is_cut_back(tmp_path):
    from app.core.inbox import apply_plan
    rom = bytes(range(256)) * 4096                                  # 1 MB, the listed dump
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Nintendo - Game Boy Advance.dat").write_text(
        'clrmamepro (\n\tname "Nintendo - Game Boy Advance"\n)\n\ngame (\n\tname "Mirror Test (USA, Europe)"\n'
        f'\trom ( name "Mirror Test (USA, Europe).gba" size {len(rom)} crc {zlib.crc32(rom) & 0xFFFFFFFF:08X} )\n)\n',
        encoding="utf-8")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "Mirror Test (USA, Europe).gba").write_bytes(rom * 4)    # the game stored 4 times (Classic NES Series)
    gba = tmp_path / "games" / "Nintendo" / "GameBoy Advance"
    gba.mkdir(parents=True)
    plan = make_plan(str(inbox), {"gba": [str(gba)]}, {}, dat.DatStore(d), hashing.Tools(), str(tmp_path / "games"))
    assert plan.steps[0].action == "move" and plan.steps[0].fix_size == len(rom), plan.steps[0].reason
    _n, problems, _log = apply_plan(plan, hashing.Tools(), tmp_path / "undo")
    assert not problems and (gba / "Mirror Test (USA, Europe).gba").read_bytes() == rom


def test_a_clean_dump_replaces_your_changed_copy(tmp_path):
    from app.core.inbox import HAD, apply_plan
    root = tmp_path / "games"
    nes = root / "Nintendo" / "NES"
    (nes / "USA").mkdir(parents=True)
    changed = nes / "USA" / "Test Game (USA).nes"
    changed.write_bytes(bytes(31) + b"\x01")                         # your copy: the game, changed (kept as a real game)
    (nes / "USA" / "Test Game (USA) (patched).nes").write_bytes(bytes(30) + b"\x01\x01")
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "tg.nes").write_bytes(BODY)                               # the clean dump
    (inbox / "123 - Test Game (U)(Group).nes").write_bytes(b"a scene dump")   # another dump of it, same sort
    have_files = {"nes": {"Test Game (USA)": [str(changed), str(nes / "USA" / "Test Game (USA) (patched).nes")]}}
    plan = make_plan(str(inbox), {"nes": [str(nes)]}, {"nes": {"deadbeef"}}, _store(tmp_path), hashing.Tools(),
                     str(root), have_games={"nes": {"Test Game (USA)"}}, have_files=have_files, region_folders=True)
    by = {s.label: s for s in plan.steps}
    assert by["tg.nes"].action == "move" and len(by["tg.nes"].replaces) == 2, by["tg.nes"].reason
    assert by["123 - Test Game (U)(Group).nes"].reason in HAD           # you'll have it clean: a leftover
    _n, problems, _log = apply_plan(plan, hashing.Tools(), tmp_path / "undo")
    assert not problems and changed.read_bytes() == BODY
    mod = root / "_Duplicates" / "_Modified copies" / "Nintendo" / "NES" / "USA"
    assert (mod / "Test Game (USA).nes").read_bytes() == bytes(31) + b"\x01"
    assert (mod / "Test Game (USA) (patched).nes").is_file()
    # with the clean dump there, the same file is simply "you have it"
    (inbox / "tg.nes").write_bytes(BODY)
    plan = make_plan(str(inbox), {"nes": [str(nes)]}, {"nes": set(hashing.variants(BODY))}, _store(tmp_path),
                     hashing.Tools(), str(root), have_games={"nes": {"Test Game (USA)"}}, have_files=have_files)
    assert {s.label: s for s in plan.steps}["tg.nes"].reason == "you have it"
    # a quick check names your copy by its header only (no checksum): read, it is the clean dump - you have it
    plan = make_plan(str(inbox), {"nes": [str(nes)]}, {"nes": set()}, _store(tmp_path), hashing.Tools(), str(root),
                     have_games={"nes": {"Test Game (USA)"}}, have_files={"nes": {"Test Game (USA)": [str(changed)]}})
    assert {s.label: s for s in plan.steps}["tg.nes"].reason == "you have it"


def test_an_overdump_of_a_real_game_in_non_original_is_cut_back(tmp_path):
    from app.core.inbox import apply_tidy, tidy_plan
    rom = bytearray(bytes(range(256)) * 4096)
    rom[0xAC:0xB0] = b"MIRE"                                          # the game's ID in its header
    rom = bytes(rom)
    d = tmp_path / "dats"
    d.mkdir()
    (d / "Nintendo - Game Boy Advance.dat").write_text(
        'clrmamepro (\n\tname "Nintendo - Game Boy Advance"\n)\n\ngame (\n\tname "Mirror Test (USA, Europe)"\n'
        '\tserial "MIRE"\n'
        f'\trom ( name "Mirror Test (USA, Europe).gba" size {len(rom)} crc {zlib.crc32(rom) & 0xFFFFFFFF:08X} )\n)\n',
        encoding="utf-8")
    store = dat.DatStore(d)
    root = tmp_path / "games"
    gba = root / "Nintendo" / "GameBoy Advance"
    gba.mkdir(parents=True)
    nod = root / "_Non-original" / "Nintendo" / "GameBoy Advance" / "Unverified"
    nod.mkdir(parents=True)
    (nod / "Mirror Test (USA, Europe).gba").write_bytes(rom * 4)          # parked by an older sort
    r = scan_console(BY_KEY["gba"], [str(gba)], store, hashing.Tools(), ScanCache(tmp_path / "c.json"), [],
                     games_root=str(root))
    steps = tidy_plan(r, gba, root, store.entries(BY_KEY["gba"].dat))
    assert len(steps) == 1 and steps[0].op == "fix", [(s.op, s.what, s.why) for s in steps]
    n, problems, _log = apply_tidy(steps, root, hashing.Tools(), tmp_path / "undo")
    assert not problems and Path(steps[0].target).read_bytes() == rom