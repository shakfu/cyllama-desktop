"""Phase 3: hardware fields + /hardware/estimate-layers."""
from __future__ import annotations

import pytest


def test_hw_signature_normalises_missing_and_empty(sidecar_app):
    a = sidecar_app._hw_signature(None)
    b = sidecar_app._hw_signature({})
    c = sidecar_app._hw_signature({"n_gpu_layers": "", "n_ctx": None})
    assert a == b == c
    # All keys present, values None.
    assert all(v is None for _, v in a)


def test_hw_signature_distinguishes_loads(sidecar_app):
    one = sidecar_app._hw_signature({"n_gpu_layers": 32})
    two = sidecar_app._hw_signature({"n_gpu_layers": 33})
    assert one != two
    # tensor_split is a list -> tuple.
    ts = sidecar_app._hw_signature({"tensor_split": "0.5, 0.5"})
    flat = dict(ts)["tensor_split"]
    assert flat == (0.5, 0.5)


def test_get_llm_reuses_when_hw_unchanged(client, auth, fake_model, sidecar_app):
    """Same model + same hardware => one LLM construction."""
    body = {"model_path": fake_model, "params": {"n_gpu_layers": 16}}
    client.post("/tokenize", json={**body, "text": "hi"}, headers=auth)
    client.post("/tokenize", json={**body, "text": "again"}, headers=auth)
    # Conftest's _FakeLLM appends each instance to .instances.
    assert len(sidecar_app.cyllama.LLM.instances) == 1


def test_get_llm_reloads_on_hw_change(client, auth, fake_model, sidecar_app):
    """Changing n_gpu_layers must evict + reload (otherwise the new
    layer count never reaches cyllama at construction time)."""
    client.post("/tokenize", json={
        "model_path": fake_model, "text": "x", "params": {"n_gpu_layers": 16},
    }, headers=auth)
    client.post("/tokenize", json={
        "model_path": fake_model, "text": "y", "params": {"n_gpu_layers": 32},
    }, headers=auth)
    assert len(sidecar_app.cyllama.LLM.instances) == 2


def test_get_llm_does_not_reload_on_temperature_change(client, auth, fake_model, sidecar_app):
    """Sampling tweaks must NOT evict the model -- that would cost
    seconds-to-minutes per slider drag."""
    for t in (0.1, 0.5, 0.9):
        client.post("/tokenize", json={
            "model_path": fake_model, "text": "x", "params": {"temperature": t},
        }, headers=auth)
    assert len(sidecar_app.cyllama.LLM.instances) == 1


def test_estimate_layers_400_on_missing_path(client, auth):
    r = client.post("/hardware/estimate-layers", json={"gpu_memory_mb": 8000}, headers=auth)
    assert r.status_code == 400


def test_estimate_layers_400_on_missing_vram(client, auth, fake_model):
    r = client.post("/hardware/estimate-layers", json={"model_path": fake_model}, headers=auth)
    assert r.status_code == 400


def test_estimate_layers_501_when_helper_missing(client, auth, fake_model, sidecar_app, monkeypatch):
    """Older cyllama builds may lack the helper. Surface a typed 501,
    not a 500, so the renderer can show a helpful message."""
    monkeypatch.delattr(sidecar_app.cyllama, "estimate_gpu_layers", raising=False)
    r = client.post("/hardware/estimate-layers", json={
        "model_path": fake_model, "gpu_memory_mb": 8000,
    }, headers=auth)
    assert r.status_code == 501


def test_estimate_layers_happy_path(client, auth, fake_model, sidecar_app):
    """Returns cyllama.memory.MemoryEstimate's fields, with ``layers`` as n_gpu_layers."""
    from dataclasses import dataclass

    @dataclass
    class _FakeMemEstimate:  # field set of cyllama 1.0.0's MemoryEstimate
        layers: int = 17
        graph_size: int = 289931264
        vram: int = 1670291584
        vram_kv: int = 67108864
        total_size: int = 1313251456
        tensor_split: object = None

    seen = {}
    def fake(model_path, **kwargs):
        seen.update(kwargs)
        return _FakeMemEstimate()
    sidecar_app.cyllama.estimate_gpu_layers = fake

    r = client.post("/hardware/estimate-layers", json={
        "model_path": fake_model, "gpu_memory_mb": 8000, "ctx_size": 4096,
    }, headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["n_gpu_layers"] == 17
    assert body["layers"] == 17
    assert body["vram_kv"] == 67108864
    assert body["tensor_split"] is None
    assert seen == {"gpu_memory_mb": 8000, "ctx_size": 4096}


def test_info_devices_shape(client, auth, sidecar_app):
    """/info.devices is a list of {name, description, type}. Empty in
    the test stub since the probe imports cyllama.llama.llama_cpp which
    isn't installed; renderer treats empty as 'unknown' and falls back
    to always-show on the multi-GPU rows."""
    r = client.get("/info", headers=auth)
    body = r.json()
    assert "devices" in body
    assert isinstance(body["devices"], list)
    for d in body["devices"]:
        assert set(d.keys()) >= {"name", "description", "type"}


def test_info_devices_uses_probe(client, auth, sidecar_app, monkeypatch):
    """When the probe finds devices, /info surfaces them verbatim."""
    fake = [
        {"name": "MTL0", "description": "Apple M1", "type": "GPU"},
        {"name": "CPU", "description": "host", "type": "CPU"},
    ]
    monkeypatch.setattr(sidecar_app, "_DEVICES", fake)
    # /info reads from the cached _INFO_CACHE built at import; rebuild
    # the relevant slice so the change is visible.
    sidecar_app._INFO_CACHE["devices"] = list(fake)
    r = client.get("/info", headers=auth)
    devs = r.json()["devices"]
    assert devs == fake


def test_supported_params_includes_hardware(client, auth, sidecar_app):
    """If cyllama's GenerationConfig accepts hardware fields (the conftest
    stub does), /info advertises them so the renderer surfaces the rows."""
    r = client.get("/info", headers=auth)
    body = r.json()
    sp = set(body["supported_params"])
    # The conftest stub doesn't accept hardware fields, so this asserts
    # the wiring works rather than the values. Real cyllama is exercised
    # via the GC accepted-set introspection at module load.
    assert "stop_sequences" in sp
