"""yujie_diagnostics 单元测试：子规则独立绩效、RankIC 与相关性矩阵。"""

import numpy as np
import pandas as pd
import pytest

import yujie_diagnostics as yd


def _make_scored_frame(n=220, seed=42):
    rng = np.random.default_rng(seed)
    close = 10 + np.cumsum(rng.normal(0.01, 0.2, n))
    close = np.maximum(close, 1.0)
    dates = pd.date_range("2023-01-01", periods=n, freq="B").strftime("%Y%m%d")
    macd_green = rng.random(n) < 0.25
    # 故意让 mos_green 与 macd_green 高度相关以测试共线性检出
    mos_green = macd_green & (rng.random(n) < 0.85)
    df = pd.DataFrame({
        "date": dates,
        "close": close,
        "macd_golden": rng.random(n) < 0.05,
        "macd_near": rng.random(n) < 0.08,
        "macd_green": macd_green,
        "mos_bottom": rng.random(n) < 0.03,
        "mos_green": mos_green,
        "breakout": rng.random(n) < 0.02,
        "rsi_golden": rng.random(n) < 0.07,
        "bull_ma": rng.random(n) < 0.15,
        "low_pos": rng.random(n) < 0.30,
        "drawdown": rng.random(n) < 0.20,
    })
    df["score"] = df[yd.RULE_COLS].sum(axis=1).astype(float)
    return df


def test_analyze_frames_empty():
    report = yd.analyze_frames([])
    assert report["sample_rows"] == 0
    assert report["rules"] == {}
    assert report["high_corr_pairs"] == []


def test_analyze_frames_detects_collinearity_and_metrics():
    frames = [_make_scored_frame(n=240, seed=s) for s in (1, 2, 3)]
    report = yd.analyze_frames(frames, horizon=20, cost=0.002, corr_threshold=0.30)
    assert report["sample_rows"] > 0
    assert set(report["rules"].keys()) == set(yd.RULE_COLS)
    assert "rank_ic" in report["rules"]["macd_green"]
    assert "net_excess" in report["rules"]["macd_green"]
    assert "t_stat" in report["rules"]["macd_green"]

    # macd_green 与 mos_green 必须出现在高相关规则对中
    pairs = {(p["rule_a"], p["rule_b"]) for p in report["high_corr_pairs"]}
    assert ("macd_green", "mos_green") in pairs
    corr_val = report["correlation"]["macd_green"]["mos_green"]
    assert corr_val > 0.7


def test_write_diagnostics_report(monkeypatch, tmp_path):
    monkeypatch.setattr(yd, "DIAG_MD", tmp_path / "d.md")
    monkeypatch.setattr(yd, "DIAG_JSON", tmp_path / "d.json")
    report = yd.analyze_frames([_make_scored_frame(n=240, seed=7)], horizon=10, cost=0.002)
    yd.write_diagnostics_report(report)
    md = (tmp_path / "d.md").read_text(encoding="utf-8")
    assert "子规则独立绩效" in md
    assert "高相关规则对" in md
    assert (tmp_path / "d.json").exists()


def test_spearman_corr_constant_returns_none():
    assert yd._spearman_corr(np.ones(20), np.arange(20, dtype=float)) is None
    assert yd._spearman_corr(np.arange(5, dtype=float), np.arange(5, dtype=float)) is None
