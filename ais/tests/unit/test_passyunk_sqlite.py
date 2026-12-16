"""Unit tests for the read-only SQLite backend for passyunk_automation lookups."""

from pathlib import Path
import pytest

from ais import passyunk_sqlite


def test_build_and_query_sqlite_db_round_trip(tmp_path):
    """Building from minimal CSV fixtures produces exact slice lookups."""
    pytest.importorskip("passyunk_automation")

    zip4_csv = tmp_path / "usps_zip4s.csv"
    zip4_csv.write_text(
        "base,pre,name,suffix,post,low,high,oeb,unit,unitlow,unithigh,unitoeb,bldg,rectype,zip,zip4\n"
        "MARKET ST,,MARKET,ST,,1200,1298,E,,,, ,CITY HALL,S,19107,3721\n"
        "MARKET ST,,MARKET,ST,,1201,1299,O,APT,1A,4B,B,,H,19107,3722\n"
        "N BROAD ST,N,BROAD,ST,,500,598,E,,,,,,S,19123,1111\n"
    )
    election_csv = tmp_path / "election_block.csv"
    election_csv.write_text(
        "base,pre,name,suffix,post,low,high,oeb,blockid,usage,status,precinct,voters,segid,zip,uspszip,std\n"
        "MARKET ST,,MARKET,ST,,1200,1298,E,05-01,R,A,0501,10,123,19107,19107,Y\n"
        "N BROAD ST,N,BROAD,ST,,500,598,E,14-02,R,A,1402,20,456,19123,19123,Y\n"
    )

    db_path = tmp_path / "test_pdata.sqlite"
    built = passyunk_sqlite.build_sqlite_db(pdata_dir=tmp_path, db_path=db_path, force=True)
    assert built == db_path
    assert passyunk_sqlite._is_db_fresh(db_path, zip4_csv, election_csv) is True

    z_rows = passyunk_sqlite._query_zip4_slice(str(db_path), "zip4_basename", "MARKET ST")
    assert len(z_rows) == 2
    assert z_rows[0].zipcode == "19107"
    assert z_rows[0].zip4 == "3721"
    assert z_rows[0].unitlow == passyunk_sqlite._EMPTY_UNIT
    assert z_rows[1].unit == "APT"
    assert z_rows[1].unitlow.num == 1
    assert z_rows[1].unitlow.post == "A"
    assert z_rows[1].unithigh.num == 4
    assert z_rows[1].unithigh.post == "B"

    z_broad = passyunk_sqlite._query_zip4_slice(str(db_path), "zip4_basename", "N BROAD ST")
    assert len(z_broad) == 1
    assert z_broad[0].zipcode == "19123"
    assert passyunk_sqlite._query_zip4_slice(str(db_path), "zip4_basename", "UNKNOWN ST") == ()

    e_rows = passyunk_sqlite._query_election_slice(str(db_path), "election_basename", "MARKET ST")
    assert len(e_rows) == 1
    assert e_rows[0].precinct == "0501"
    assert e_rows[0].blockid == "05-01"

    # Modifying a CSV invalidates freshness
    zip4_csv.write_text(zip4_csv.read_text() + "PINE ST,,PINE,ST,,900,998,E,,,,,S,19107,4444\n")
    assert passyunk_sqlite._is_db_fresh(db_path, zip4_csv, election_csv) is False


def test_install_respects_opt_out_env_var(monkeypatch):
    """AIS_PASSYUNK_SQLITE=false cleanly disables the SQLite hook."""
    monkeypatch.setattr(passyunk_sqlite, "_INSTALLED", False)
    monkeypatch.setenv("AIS_PASSYUNK_SQLITE", "false")
    assert passyunk_sqlite.install_sqlite_backend() is False
