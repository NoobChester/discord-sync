from pathlib import Path

from discord_sync.env_menu import (
    CHANNELS_KEY,
    GUILD_KEY,
    MAX_SLOTS,
    TOKEN_KEY,
    LabelCache,
    get_history,
    parse_channel_ids,
    read_env_file,
    record_history,
    select_targets_interactively,
    write_env_file,
)


def test_history_evicts_oldest_beyond_ten_and_promotes_selected(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    entries: dict[str, str] = {}

    for i in range(12):
        record_history(entries, TOKEN_KEY, f"tok-{i}")

    history = get_history(entries, TOKEN_KEY)
    assert len(history) == MAX_SLOTS
    assert history[0] == "tok-11"
    assert history[-1] == "tok-2"
    assert "tok-0" not in history
    assert "tok-1" not in history

    # Promoting an older entry moves it to slot 0 without duplicating
    record_history(entries, TOKEN_KEY, "tok-5")
    write_env_file(env_path, entries)

    reloaded = read_env_file(env_path)
    reloaded_history = get_history(reloaded, TOKEN_KEY)
    assert reloaded[TOKEN_KEY] == "tok-5"
    assert reloaded_history[0] == "tok-5"
    assert len(reloaded_history) == MAX_SLOTS
    assert reloaded_history.count("tok-5") == 1


def test_comma_separated_channel_ids_and_blank_all_channels_roundtrip(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    entries: dict[str, str] = {}

    record_history(entries, CHANNELS_KEY, "111,222,333")
    record_history(entries, CHANNELS_KEY, "")
    write_env_file(env_path, entries)

    reloaded = read_env_file(env_path)
    history = get_history(reloaded, CHANNELS_KEY)
    assert history == ["", "111,222,333"]
    assert parse_channel_ids(history[0]) == []
    assert parse_channel_ids(history[1]) == ["111", "222", "333"]


def test_interactive_selection_menus_save_and_reuse_slots(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    labels_path = tmp_path / "labels.json"

    # First run: enter new values (choosing 'n' for each, blank for all channels)
    inputs_run1 = iter(["n", "n", "999888777", "n", ""])
    secrets_run1 = iter(["bot-secret-token-1234"])
    outputs: list[str] = []

    res1 = select_targets_interactively(
        env_path=env_path,
        labels_path=labels_path,
        input_fn=lambda _: next(inputs_run1),
        secret_input_fn=lambda _: next(secrets_run1),
        output_fn=outputs.append,
    )
    assert res1.bot_token == "bot-secret-token-1234"
    assert res1.guild_id == "999888777"
    assert res1.channel_ids == []

    # Cache friendly label and verify second run can pick slot 0 for all three
    labels = LabelCache.load(labels_path)
    labels.guilds["999888777"] = "My Server"
    labels.save(labels_path)

    inputs_run2 = iter(["0", "0", "0"])
    outputs2: list[str] = []
    res2 = select_targets_interactively(
        env_path=env_path,
        labels_path=labels_path,
        input_fn=lambda _: next(inputs_run2),
        secret_input_fn=lambda _: "",
        output_fn=outputs2.append,
    )
    assert res2 == res1
    assert any("My Server (999888777)" in line for line in outputs2)
