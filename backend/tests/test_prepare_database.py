from unittest.mock import AsyncMock, MagicMock
from pathlib import Path

import pytest

from app import prepare_database as preparation


def test_credentials_use_environment_and_do_not_inherit_pg_service(monkeypatch):
    monkeypatch.setenv("PGSERVICE", "unrelated")
    env = preparation.postgres_environment(
        "postgresql+asyncpg://postgres.project:p%40ss@source:5432/postgres?sslmode=require")
    assert env["PGPASSWORD"] == "p@ss"
    assert env["PGUSER"] == "postgres.project"
    assert env["PGSSLMODE"] == "require"
    assert "PGSERVICE" not in env


@pytest.mark.asyncio
async def test_completed_import_never_contacts_source(monkeypatch):
    target = AsyncMock()
    target.scalar.return_value = True
    engine = MagicMock(side_effect=AssertionError("Must not contact retired source"))
    monkeypatch.setattr(preparation, "database_engine", engine)
    await preparation.import_once(target, "retired-source", "target")
    engine.assert_not_called()


@pytest.mark.asyncio
async def test_requires_stopped_writers(monkeypatch):
    monkeypatch.delenv("DATABASE_IMPORT_WRITERS_STOPPED", raising=False)
    target = AsyncMock()
    target.scalar.return_value = False
    with pytest.raises(RuntimeError, match="Stop all old"):
        await preparation.import_once(target, "source", "target")
    target.execute.assert_not_called()


@pytest.mark.asyncio
async def test_never_overwrites_nonempty_destination(monkeypatch):
    monkeypatch.setenv("DATABASE_IMPORT_WRITERS_STOPPED", "yes")
    target = AsyncMock()
    target.scalar.return_value = False
    monkeypatch.setattr(preparation, "public_objects", AsyncMock(return_value=[("wallets", "r")]))
    tool = AsyncMock()
    monkeypatch.setattr(preparation, "run_tool", tool)
    with pytest.raises(RuntimeError, match="destination is not empty"):
        await preparation.import_once(target, "source", "target")
    tool.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["success", "mismatch", "restore_failure"])
async def test_verifies_contents_before_recording_completion(monkeypatch, mode):
    monkeypatch.setenv("DATABASE_IMPORT_WRITERS_STOPPED", "yes")
    target = AsyncMock()
    target.scalar.return_value = False
    source = AsyncMock()
    source.execution_options.return_value = source
    source.scalar.side_effect = [True, "snapshot-id"]
    source.begin = MagicMock()
    source.begin.return_value.__aenter__ = AsyncMock()
    source.begin.return_value.__aexit__ = AsyncMock(return_value=False)
    engine = MagicMock()
    engine.connect.return_value.__aenter__ = AsyncMock(return_value=source)
    engine.connect.return_value.__aexit__ = AsyncMock(return_value=False)
    engine.begin.return_value.__aenter__ = AsyncMock(return_value=source)
    engine.begin.return_value.__aexit__ = AsyncMock(return_value=False)
    engine.dispose = AsyncMock()
    monkeypatch.setattr(preparation, "database_engine", lambda _: engine)
    monkeypatch.setattr(preparation, "public_objects", AsyncMock(return_value=[]))
    expected = {(name, "r"): (2, 100, 200) for name in
                ("users", "wallets", "orders", "inventory_items", "deposit_addresses")}
    expected[("address_seq", "S")] = (5, True)
    monkeypatch.setattr(preparation, "manifest", AsyncMock(side_effect=[
        expected, expected, {} if mode == "mismatch" else expected]))
    async def simulate_tool(*args, **kwargs):
        if "--list" in args:
            output = next(arg.removeprefix("--file=") for arg in args if arg.startswith("--file="))
            Path(output).write_text("6; 2615 2200 SCHEMA - public postgres\n"
                                    "7; 1259 100 TABLE public wallets postgres\n", encoding="utf-8")
        elif args[0] == "pg_restore":
            output = next(arg.removeprefix("--use-list=") for arg in args if arg.startswith("--use-list="))
            assert "SCHEMA - public" not in Path(output).read_text(encoding="utf-8")
            assert "TABLE public wallets" in Path(output).read_text(encoding="utf-8")
            if mode == "restore_failure":
                raise RuntimeError("Restore failed")
    tool = AsyncMock(side_effect=simulate_tool)
    monkeypatch.setattr(preparation, "run_tool", tool)
    source_url = "postgresql://u:secret@source/db"
    target_url = "postgresql://u:secret@target/db"
    if mode != "success":
        with pytest.raises(RuntimeError, match="verification failed|Restore failed"):
            await preparation.import_once(target, source_url, target_url)
        target.execute.assert_not_called()
        target.commit.assert_not_called()
    else:
        await preparation.import_once(target, source_url, target_url)
        assert "CREATE TABLE" in str(target.execute.call_args_list[0].args[0])
        target.commit.assert_awaited_once()
    dump, listing, restore = tool.call_args_list
    assert "--snapshot=snapshot-id" in dump.args
    assert "--single-transaction" in restore.args
    assert "--clean" not in restore.args
    assert "secret" not in str(dump.args) + str(restore.args)
    engine.dispose.assert_awaited_once()


@pytest.mark.asyncio
async def test_subprocess_failure_is_reported_without_raw_output(monkeypatch):
    process = AsyncMock()
    process.wait.return_value = 1
    process.stderr.read.side_effect = [
        b'pg_restore: error: could not execute query: ERROR: schema "public" already exists\n'
        b'Command was: CREATE SCHEMA public;\nDETAIL: private customer data\n', b'']
    monkeypatch.setattr(preparation.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    with pytest.raises(RuntimeError, match="Import is not marked complete") as failure:
        await preparation.run_tool("pg_restore", "archive.dump")
    assert 'schema "public" already exists' in str(failure.value)
    assert "CREATE SCHEMA" not in str(failure.value)
    assert "private customer" not in str(failure.value)


def test_tool_diagnostics_redact_passwords_urls_and_literals():
    message = preparation.tool_error_summary(
        b"pg_restore: error: connection postgresql://user:hunter2@host/db failed password=hunter2 'row data'\n"
        b"DETAIL: another private row\n", {"PGPASSWORD": "hunter2"})
    assert "hunter2" not in message
    assert "postgresql://" not in message
    assert "row data" not in message
    assert "private row" not in message


def test_identifier_quoting():
    assert preparation.quote('a"b') == '"a""b"'


def test_restore_reuses_only_public_schema_and_preserves_all_contents():
    entries = [
        "; Archive TOC\n",
        "6; 2615 2200 SCHEMA - public pg_database_owner\n",
        "7; 2615 2201 SCHEMA - other postgres\n",
        "8; 1259 2202 TABLE public wallets postgres\n",
        "9; 0 2202 TABLE DATA public wallets postgres\n",
        "10; 0 2203 SEQUENCE SET public deposit_index postgres\n",
        "11; 0 0 COMMENT - SCHEMA public postgres\n",
        "12; 2606 2204 FK CONSTRAINT public wallets wallets_user_id_fkey postgres\n",
    ]
    assert preparation.restore_contents_listing("".join(entries)) == "".join(
        [entries[0], *entries[2:]])


@pytest.mark.asyncio
async def test_asyncpg_byte_relation_types_include_table_data_and_sequences():
    connection = AsyncMock()
    result = MagicMock()
    result.all.return_value = [("wallets", b"r"), ("address_seq", b"S")]
    connection.execute.return_value = result
    objects = await preparation.public_objects(connection)
    assert objects == [("wallets", "r"), ("address_seq", "S")]

    table_result = MagicMock()
    table_result.one.return_value = (2, 100, 200)
    sequence_result = MagicMock()
    sequence_result.one.return_value = (5, True)
    # SET timezone, SET float precision, object listing, table checksum, sequence.
    connection.execute.side_effect = [None, None, result, table_result, sequence_result]
    assert await preparation.manifest(connection) == {
        ("wallets", "r"): (2, 100, 200),
        ("address_seq", "S"): (5, True),
    }
