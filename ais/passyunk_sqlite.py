"""Read-only SQLite backend for passyunk_automation's USPS ZIP+4 and election lookups.

Eliminates ~150 MB of eager Python object overhead per process without modifying
upstream `passyunk` or `passyunk_automation` source repositories.

At Docker build time (or lazily on first local run), compiles:
  - passyunk_automation/pdata/usps_zip4s.csv
  - passyunk_automation/pdata/election_block.csv
into a compact read-only SQLite database (~12 MB) opened with `?mode=ro&immutable=1`
so the OS page cache shares the data across all Gunicorn workers.

CLI usage:
    python -m ais.passyunk_sqlite build
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading

_SCHEMA_VERSION = "1"
_DB_FILENAME = "passyunk_pdata.sqlite"
_TLS = threading.local()
_INSTALLED = False


@dataclass(slots=True, frozen=True)
class _UnitNum:
    full: str
    pre: str
    post: str
    num: int


_EMPTY_UNIT = _UnitNum("", "", "", -1)


@dataclass(slots=True, frozen=True)
class _Zip4Row:
    base: str
    pre: str
    name: str
    suffix: str
    post: str
    low: int
    high: int
    oeb: str
    unit: str
    unitlow: _UnitNum
    unithigh: _UnitNum
    unitoeb: str
    buildingorfirm: str
    recordtype: str
    zipcode: str
    zip4: str


@dataclass(slots=True, frozen=True)
class _ElectionRow:
    base: str
    pre: str
    name: str
    suffix: str
    post: str
    low: int
    high: int
    oeb: str
    blockid: str
    usage: str
    status: str
    precinct: str
    votercount: str
    segid: str
    zipcode: str
    uspszip: str
    standardized: str


def _file_sig(path: Path) -> str:
    if not path.is_file():
        return "missing"
    st = path.stat()
    return f"{st.st_mtime_ns}:{st.st_size}"


def _default_pdata_dir() -> Path | None:
    try:
        import passyunk_automation
    except ImportError:
        return None
    return Path(passyunk_automation.__file__).resolve().parent / "pdata"


def _default_db_path(pdata_dir: Path) -> Path:
    env_path = os.environ.get("AIS_PASSYUNK_SQLITE_PATH")
    if env_path:
        return Path(env_path)
    return pdata_dir / _DB_FILENAME


def _is_db_fresh(db_path: Path, zip4_csv: Path, election_csv: Path) -> bool:
    if not db_path.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        try:
            meta = dict(conn.execute("SELECT key, value FROM _meta").fetchall())
        finally:
            conn.close()
    except sqlite3.Error:
        return False

    return (
        meta.get("schema_version") == _SCHEMA_VERSION
        and meta.get("zip4_sig") == _file_sig(zip4_csv)
        and meta.get("election_sig") == _file_sig(election_csv)
    )


def build_sqlite_db(
    pdata_dir: Path | None = None,
    db_path: Path | None = None,
    *,
    force: bool = False,
) -> Path:
    """Compile passyunk_automation CSV files into a read-only SQLite database."""
    from passyunk_automation import zip4 as pa_zip4

    pdata_dir = pdata_dir or _default_pdata_dir()
    if pdata_dir is None:
        raise RuntimeError("passyunk_automation is not installed")

    zip4_csv = pdata_dir / "usps_zip4s.csv"
    election_csv = pdata_dir / "election_block.csv"
    db_path = db_path or _default_db_path(pdata_dir)

    if not force and _is_db_fresh(db_path, zip4_csv, election_csv):
        return db_path

    db_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".passyunk_pdata_", suffix=".sqlite.tmp", dir=str(db_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        conn = sqlite3.connect(str(tmp_path))
        conn.execute("PRAGMA journal_mode = OFF")
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA page_size = 4096")

        conn.executescript(
            """
            CREATE TABLE _meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE zip4 (
                row_idx INTEGER PRIMARY KEY,
                base TEXT NOT NULL,
                pre TEXT NOT NULL,
                name TEXT NOT NULL,
                suffix TEXT NOT NULL,
                post TEXT NOT NULL,
                low INTEGER NOT NULL,
                high INTEGER NOT NULL,
                oeb TEXT NOT NULL,
                unit TEXT NOT NULL,
                ulow_full TEXT NOT NULL,
                ulow_pre TEXT NOT NULL,
                ulow_post TEXT NOT NULL,
                ulow_num INTEGER NOT NULL,
                uhigh_full TEXT NOT NULL,
                uhigh_pre TEXT NOT NULL,
                uhigh_post TEXT NOT NULL,
                uhigh_num INTEGER NOT NULL,
                unitoeb TEXT NOT NULL,
                buildingorfirm TEXT NOT NULL,
                recordtype TEXT NOT NULL,
                zipcode TEXT NOT NULL,
                zip4 TEXT NOT NULL
            );

            CREATE TABLE zip4_basename (
                key TEXT PRIMARY KEY,
                low INTEGER NOT NULL,
                high INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE zip4_name (
                key TEXT PRIMARY KEY,
                low INTEGER NOT NULL,
                high INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE election (
                row_idx INTEGER PRIMARY KEY,
                base TEXT NOT NULL,
                pre TEXT NOT NULL,
                name TEXT NOT NULL,
                suffix TEXT NOT NULL,
                post TEXT NOT NULL,
                low INTEGER NOT NULL,
                high INTEGER NOT NULL,
                oeb TEXT NOT NULL,
                blockid TEXT NOT NULL,
                usage TEXT NOT NULL,
                status TEXT NOT NULL,
                precinct TEXT NOT NULL,
                votercount TEXT NOT NULL,
                segid TEXT NOT NULL,
                zipcode TEXT NOT NULL,
                uspszip TEXT NOT NULL,
                standardized TEXT NOT NULL
            );

            CREATE TABLE election_basename (
                key TEXT PRIMARY KEY,
                low INTEGER NOT NULL,
                high INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE election_name (
                key TEXT PRIMARY KEY,
                low INTEGER NOT NULL,
                high INTEGER NOT NULL
            ) WITHOUT ROWID;
            """
        )

        # Load usps_zip4s.csv preserving exact upstream slice bounds
        has_zip4 = zip4_csv.is_file()
        if has_zip4:
            parse_unit_num = pa_zip4.parse_unit_num
            z_rows = []
            z_name_idx: dict[str, tuple[int, int]] = {}
            z_base_idx: dict[str, tuple[int, int]] = {}
            i = 0
            j = 0
            jbase = 0
            p_name = ""
            p_base = ""
            with zip4_csv.open("r", newline="") as f:
                for row in csv.reader(f):
                    if i == 0:
                        i += 1
                        continue
                    c_base = row[0]
                    c_name = row[2]
                    if c_name != p_name:
                        z_name_idx[p_name] = (j - 1, i - 1)
                        j = i
                    if c_base != p_base:
                        z_base_idx[p_base] = (jbase - 1, i - 1)
                        jbase = i

                    ulow = parse_unit_num(row[9].strip())
                    uhigh = parse_unit_num(row[10].strip())
                    z_rows.append(
                        (
                            i - 1,
                            c_base,
                            row[1],
                            c_name,
                            row[3],
                            row[4],
                            int(row[5]),
                            int(row[6]),
                            row[7],
                            row[8].strip(),
                            ulow.full,
                            ulow.pre,
                            ulow.post,
                            ulow.num,
                            uhigh.full,
                            uhigh.pre,
                            uhigh.post,
                            uhigh.num,
                            row[11],
                            row[12].strip(),
                            row[13].strip(),
                            row[14],
                            row[15],
                        )
                    )
                    p_name = c_name
                    p_base = c_base
                    i += 1
            z_base_idx[p_base] = (jbase - 1, i - 1)

            conn.executemany(
                "INSERT INTO zip4 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                z_rows,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO zip4_basename VALUES (?,?,?)",
                ((k, lo, hi) for k, (lo, hi) in z_base_idx.items()),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO zip4_name VALUES (?,?,?)",
                ((k, lo, hi) for k, (lo, hi) in z_name_idx.items()),
            )
            del z_rows, z_base_idx, z_name_idx

        # Load election_block.csv preserving exact upstream slice bounds
        has_election = election_csv.is_file()
        if has_election:
            e_rows = []
            e_name_idx: dict[str, tuple[int, int]] = {}
            e_base_idx: dict[str, tuple[int, int]] = {}
            i = 0
            j = 0
            jbase = 0
            p_name = ""
            p_base = ""
            with election_csv.open("r", newline="") as f:
                for row in csv.reader(f):
                    if i == 0:
                        i += 1
                        continue
                    c_base = row[0]
                    c_name = row[2]
                    if c_name != p_name:
                        e_name_idx[p_name] = (j - 1, i - 1)
                        j = i
                    if c_base != p_base:
                        e_base_idx[p_base] = (jbase - 1, i - 1)
                        jbase = i
                    low_val = int(row[5]) if row[5].strip() else 0
                    high_val = int(row[6]) if row[6].strip() else 0
                    e_rows.append(
                        (
                            i - 1,
                            c_base,
                            row[1],
                            c_name,
                            row[3],
                            row[4],
                            low_val,
                            high_val,
                            row[7],
                            row[8],
                            row[9],
                            row[10],
                            row[11],
                            row[12],
                            row[13],
                            row[14],
                            row[15],
                            row[16],
                        )
                    )
                    p_name = c_name
                    p_base = c_base
                    i += 1
            e_base_idx[p_base] = (jbase - 1, i - 1)

            conn.executemany(
                "INSERT INTO election VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                e_rows,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO election_basename VALUES (?,?,?)",
                ((k, lo, hi) for k, (lo, hi) in e_base_idx.items()),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO election_name VALUES (?,?,?)",
                ((k, lo, hi) for k, (lo, hi) in e_name_idx.items()),
            )
            del e_rows, e_base_idx, e_name_idx

        conn.executemany(
            "INSERT INTO _meta VALUES (?, ?)",
            [
                ("schema_version", _SCHEMA_VERSION),
                ("zip4_sig", _file_sig(zip4_csv)),
                ("election_sig", _file_sig(election_csv)),
                ("has_zip4", "1" if has_zip4 else "0"),
                ("has_election", "1" if has_election else "0"),
            ],
        )
        conn.commit()
        conn.execute("VACUUM")
        conn.close()

        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, db_path)
        return db_path
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _get_readonly_conn(db_path: str) -> sqlite3.Connection:
    pid = os.getpid()
    conn = getattr(_TLS, "conn", None)
    if (
        conn is not None
        and getattr(_TLS, "pid", None) == pid
        and getattr(_TLS, "path", None) == db_path
    ):
        return conn
    conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
    _TLS.conn = conn
    _TLS.pid = pid
    _TLS.path = db_path
    return conn


def _make_unit(full: str, pre: str, post: str, num: int) -> _UnitNum:
    if not full and not pre and not post and num == -1:
        return _EMPTY_UNIT
    return _UnitNum(full, pre, post, num)


def _query_zip4_slice(db_path: str, index_table: str, key: str) -> tuple[_Zip4Row, ...]:
    conn = _get_readonly_conn(db_path)
    bounds = conn.execute(
        f"SELECT low, high FROM {index_table} WHERE key = ?", (key,)
    ).fetchone()
    if bounds is None:
        return ()
    lo, hi = bounds
    if hi <= lo:
        return ()
    rows = conn.execute(
        """
        SELECT base, pre, name, suffix, post, low, high, oeb, unit,
               ulow_full, ulow_pre, ulow_post, ulow_num,
               uhigh_full, uhigh_pre, uhigh_post, uhigh_num,
               unitoeb, buildingorfirm, recordtype, zipcode, zip4
        FROM zip4
        WHERE row_idx >= ? AND row_idx < ?
        ORDER BY row_idx
        """,
        (max(lo, 0), hi),
    ).fetchall()
    return tuple(
        _Zip4Row(
            base=r[0],
            pre=r[1],
            name=r[2],
            suffix=r[3],
            post=r[4],
            low=r[5],
            high=r[6],
            oeb=r[7],
            unit=r[8],
            unitlow=_make_unit(r[9], r[10], r[11], r[12]),
            unithigh=_make_unit(r[13], r[14], r[15], r[16]),
            unitoeb=r[17],
            buildingorfirm=r[18],
            recordtype=r[19],
            zipcode=r[20],
            zip4=r[21],
        )
        for r in rows
    )


def _query_election_slice(
    db_path: str, index_table: str, key: str
) -> tuple[_ElectionRow, ...]:
    conn = _get_readonly_conn(db_path)
    bounds = conn.execute(
        f"SELECT low, high FROM {index_table} WHERE key = ?", (key,)
    ).fetchone()
    if bounds is None:
        return ()
    lo, hi = bounds
    if hi <= lo:
        return ()
    rows = conn.execute(
        """
        SELECT base, pre, name, suffix, post, low, high, oeb, blockid,
               usage, status, precinct, votercount, segid, zipcode,
               uspszip, standardized
        FROM election
        WHERE row_idx >= ? AND row_idx < ?
        ORDER BY row_idx
        """,
        (max(lo, 0), hi),
    ).fetchall()
    return tuple(_ElectionRow(*r) for r in rows)


def _ensure_ready_db(pdata_dir: Path) -> Path:
    zip4_csv = pdata_dir / "usps_zip4s.csv"
    election_csv = pdata_dir / "election_block.csv"
    primary_path = _default_db_path(pdata_dir)
    if _is_db_fresh(primary_path, zip4_csv, election_csv):
        return primary_path

    try:
        return build_sqlite_db(pdata_dir=pdata_dir, db_path=primary_path)
    except OSError:
        # Read-only site-packages (e.g., non-root container without prebuilt DB)
        fallback = Path(tempfile.gettempdir()) / _DB_FILENAME
        return build_sqlite_db(pdata_dir=pdata_dir, db_path=fallback)


def install_sqlite_backend() -> bool:
    """Patch passyunk_automation.zip4 and .election to query read-only SQLite.

    Must be called BEFORE `passyunk.parser` is imported so `create_zip4_lookup()`
    and `create_election_lookup()` never load the CSVs into Python heap memory.
    Returns True if installed, False if skipped (disabled or package absent).
    """
    global _INSTALLED
    if _INSTALLED:
        return True

    if os.environ.get("AIS_PASSYUNK_SQLITE", "true").lower() in ("false", "0", "no"):
        return False

    pdata_dir = _default_pdata_dir()
    if pdata_dir is None:
        return False

    zip4_csv = pdata_dir / "usps_zip4s.csv"
    election_csv = pdata_dir / "election_block.csv"
    if not zip4_csv.is_file() and not election_csv.is_file():
        return False

    from passyunk_automation import election as pa_election
    from passyunk_automation import zip4 as pa_zip4

    db_path = str(_ensure_ready_db(pdata_dir))
    cache_size = int(os.environ.get("AIS_PASSYUNK_SQLITE_CACHE_SIZE", "256"))

    conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
    try:
        meta = dict(conn.execute("SELECT key, value FROM _meta").fetchall())
    finally:
        conn.close()

    has_zip4 = meta.get("has_zip4") == "1"
    has_election = meta.get("has_election") == "1"

    @lru_cache(maxsize=cache_size)
    def is_zip4_base(test: str):
        return _query_zip4_slice(db_path, "zip4_basename", test)

    @lru_cache(maxsize=cache_size)
    def is_zip4_name(test: str):
        return _query_zip4_slice(db_path, "zip4_name", test)

    @lru_cache(maxsize=cache_size)
    def is_election_base(test: str):
        return _query_election_slice(db_path, "election_basename", test)

    @lru_cache(maxsize=cache_size)
    def is_election_name(test: str):
        return _query_election_slice(db_path, "election_name", test)

    def create_zip4_lookup() -> bool:
        return has_zip4

    def create_election_lookup() -> bool:
        return has_election

    pa_zip4.create_zip4_lookup = create_zip4_lookup
    pa_zip4.is_zip4_base = is_zip4_base
    pa_zip4.is_zip4_name = is_zip4_name

    pa_election.create_election_lookup = create_election_lookup
    pa_election.is_election_base = is_election_base
    pa_election.is_election_name = is_election_name

    _INSTALLED = True
    return True


def _main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "build":
        force = "--force" in argv[2:]
        out = build_sqlite_db(force=force)
        size_mb = out.stat().st_size / (1024 * 1024)
        print(f"Built Passyunk SQLite lookup DB at {out} ({size_mb:.2f} MB)")
        return 0
    print("Usage: python -m ais.passyunk_sqlite build [--force]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
