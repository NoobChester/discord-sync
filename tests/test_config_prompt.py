from discord_sync.config_prompt import SyncConfig, prompt_sync_config


def test_accept_defaults_directly() -> None:
    inputs = iter([""])
    outputs: list[str] = []
    cfg = prompt_sync_config(input_fn=lambda _: next(inputs), output_fn=outputs.append)
    assert cfg == SyncConfig()
    assert cfg.sync_mode == "one-shot"
    assert cfg.download_media is False
    assert cfg.max_attachment_mb == 25.0
    assert cfg.refresh_hours == 24.0
    assert cfg.full_resync is False


def test_custom_config_blank_keeps_defaults() -> None:
    # Customize = y, then blank for every setting (one-shot skips watch interval)
    inputs = iter(["y", "", "", "", "", ""])
    cfg = prompt_sync_config(input_fn=lambda _: next(inputs), output_fn=lambda _: None)
    assert cfg == SyncConfig()


def test_custom_config_watch_and_overrides() -> None:
    inputs = iter(["y", "watch", "30", "y", "0", "12", "y"])
    cfg = prompt_sync_config(input_fn=lambda _: next(inputs), output_fn=lambda _: None)
    assert cfg.sync_mode == "watch"
    assert cfg.watch_interval_seconds == 30
    assert cfg.download_media is True
    assert cfg.max_attachment_mb == 0.0
    assert cfg.refresh_hours == 12.0
    assert cfg.full_resync is True
