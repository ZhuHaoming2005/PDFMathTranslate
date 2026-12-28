import tomllib

import pytest
from pydantic import ValidationError

from pdftrans.config.models import AppConfig, JobOptions, ProviderProfile
from pdftrans.config.store import KeyUpdate, ProfileManager, load_config


def test_macos_uses_xdg_config_path_without_creating_it(monkeypatch, tmp_path):
    from pdftrans.config import paths

    monkeypatch.setattr(paths, "platform", "darwin")
    # XDG requires a POSIX absolute path. On Windows, resolve it on the temporary drive.
    monkeypatch.chdir(tmp_path)
    xdg_home = "/" + tmp_path.relative_to(tmp_path.anchor).as_posix()
    monkeypatch.setenv("XDG_CONFIG_HOME", xdg_home)
    assert paths.config_path().resolve() == tmp_path / "pdftrans" / "config.toml"
    assert not list(tmp_path.iterdir())


def test_legacy_key_reference_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("OLD_KEY", "ignored")
    file = tmp_path / "config.toml"
    file.write_text(
        '[profiles.d]\npreset = "deepseek"\napi_key_env = "OLD_KEY"\nmodel_revision = "v1"'
    )
    profile = load_config(file).profiles["d"]
    assert profile.preset == "deepseek"
    assert not profile.public()["has_api_key"]
    assert "model_revision" not in profile.public()


def test_atomic_roundtrip_and_secret_redaction(tmp_path, monkeypatch):
    file = tmp_path / "config.toml"
    manager = ProfileManager(file)
    assert manager.config == AppConfig() and not file.exists()
    monkeypatch.setenv("FIRST", "fake-not-to-be-saved")
    profile = ProviderProfile(
        preset="deepseek", options={"json_mode": True, "thinking_mode": "disabled"}
    )
    manager.put("d", profile, KeyUpdate(action="replace", api_key="FIRST"))
    assert load_config(file).profiles["d"].public()["has_api_key"]
    assert "api_key" not in manager.config.profiles["d"].public()
    assert "fake-not-to-be-saved" not in file.read_text()
    assert "FIRST" not in manager.config.model_dump_json()
    manager.put("d", profile, KeyUpdate())
    assert tomllib.loads(file.read_text())["profiles"]["d"]["api_key"] == "FIRST"
    manager.put("d", profile, KeyUpdate(action="clear"))
    assert "api_key" not in file.read_text()
    assert list(tmp_path.iterdir()) == [file]
    assert manager.config.defaults.profile == "d"
    manager.delete("d")
    assert manager.config.defaults.profile is None


@pytest.mark.parametrize("value", ["******", "", "x\ny", "密钥", " token"])
def test_bad_api_key(value):
    with pytest.raises(ValueError):
        KeyUpdate(action="replace", api_key=value)


@pytest.mark.parametrize(
    "value",
    [
        "https://key@host",
        "http://x/?key=y",
        "ftp://x",
        "not a url",
        "https://example.org/#secret",
        "http://bad host",
        "http://x:98765",
    ],
)
def test_bad_endpoints(value):
    with pytest.raises(ValueError):
        ProviderProfile(endpoint=value, model="test")


def test_reject_legacy_and_unknown_fields():
    for config in (
        {"schema_version": 2},
        {"profiles": {"foo": {"api_key": " ", "preset": "openai"}}},
        {"app": {"max_workers": 2}},
        {"translation": {"lang_in": "en"}},
    ):
        with pytest.raises(ValidationError):
            AppConfig.model_validate(config)
    for key in (
        "watermark_output_mode",
        "endpoint",
        "api_key",
        "extract_cli",
        "profile_options",
        "unknown",
    ):
        with pytest.raises(ValidationError):
            JobOptions.model_validate({key: "test"})


@pytest.mark.parametrize("pages", ["2,0", "2-1", "1,,2", "-", "2--5", "0-4", "7a", "1,"])
def test_invalid_ranges(pages):
    with pytest.raises(ValueError):
        JobOptions(pages=pages)


def test_language_and_page_normalization():
    opts = JobOptions(lang_out="zh_hant", lang_in="EN", pages=" -2, 5-,2 ")
    assert opts.lang_out == "zh-TW" and opts.lang_in == "en"
    assert opts.selected_pages(6) == [1, 2, 5, 6]
    with pytest.raises(ValueError):
        opts.selected_pages(4)
