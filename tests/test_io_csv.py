from __future__ import annotations

import json
from pathlib import Path

import pytest

import src.io_csv as io_csv
from src.models import (
    HOLDINGS_FIELDS,
    HISTORY_FIELDS,
    Holding,
    HistoryRecord,
)


def _configure_tmp_dirs(monkeypatch, tmp_path):
    monkeypatch.setattr(io_csv, "DATA_DIR", tmp_path)
    monkeypatch.setattr(io_csv, "BACKUP_DIR", tmp_path / "backup")
    # SETTINGS_PATH はモジュールロード時に DATA_DIR から確定済みのため個別に差し替える。
    monkeypatch.setattr(io_csv, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(io_csv.time, "sleep", lambda _seconds: None)


def test_atomic_write_retries_permission_error(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "sample.csv"
    original_replace = Path.replace
    attempts = 0

    def flaky_replace(self, destination):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("locked")
        return original_replace(self, destination)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    io_csv._atomic_write(target, [{"value": "1"}], ["value"], backup=False)
    assert attempts == 3
    assert target.read_text(encoding="utf-8").splitlines() == ["value", "1"]


def test_atomic_write_reports_file_lock(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "sample.csv"
    monkeypatch.setattr(Path, "replace", lambda *_args: (_ for _ in ()).throw(PermissionError("locked")))
    with pytest.raises(PermissionError, match="Excel"):
        io_csv._atomic_write(target, [{"value": "1"}], ["value"], backup=False)


def test_atomic_write_prunes_old_backups(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "sample.csv"
    target.write_text("value\nold\n", encoding="utf-8")
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    for index in range(io_csv._BACKUP_KEEP_PER_FILE):
        (backup_dir / f"sample_20260530T000000{index:06d}+0900.csv").write_text(
            "old", encoding="utf-8"
        )
    io_csv._atomic_write(target, [{"value": "new"}], ["value"])
    assert len(list(backup_dir.glob("sample_*.csv"))) == io_csv._BACKUP_KEEP_PER_FILE


# ---- エクスポート / インポート（外部パス・BOM 付き UTF-8・往復可能） ----


def _history(date: str, **kw) -> HistoryRecord:
    base = dict(
        record_date=date,
        total_market_value_jpy=None,
        total_book_value_jpy=None,
        total_dividend_jpy=None,
        total_benefit_jpy=None,
        total_profit_jpy=None,
        total_withdrawal_income_jpy=None,
        total_fixed_withdrawal_income_jpy=None,
        source="app",
    )
    base.update(kw)
    return HistoryRecord(**base)


def _holding(symbol: str, **kw) -> Holding:
    base = dict(
        symbol=symbol,
        name="日本株サンプル",  # Excel での BOM 確認用に日本語を含める
        asset_type="stock",
        currency="JPY",
        shares=100.0,
        avg_cost=1500.0,
        account="特定",
        annual_div_ps_gross_override=None,
        annual_div_ps_net_override=None,
        div_forecast_as_of_override=None,
        annual_benefit_jpy=0.0,
        withdrawal_fixed_jpy=None,
        withdrawal_rate=None,
        tax_rate=None,
        active=True,
    )
    base.update(kw)
    return Holding(**base)


def test_export_history_csv_is_sorted_and_roundtrips(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "export" / "history.csv"
    target.parent.mkdir()
    records = [
        _history("2024-12-01", total_market_value_jpy=200.0),
        _history("2024-01-01", total_market_value_jpy=100.0, total_benefit_jpy=0.0),
    ]
    io_csv.export_history_csv(target, records)
    # 昇順で書き出され、read_history_csv で同値に読み戻せる（0.0 も保持）。
    loaded = io_csv.read_history_csv(target)
    assert [r.record_date for r in loaded] == ["2024-01-01", "2024-12-01"]
    assert loaded[0].total_market_value_jpy == 100.0
    assert loaded[0].total_benefit_jpy == 0.0  # 明示 0 が空に潰れない
    assert loaded[1].total_market_value_jpy == 200.0


def test_export_csv_writes_bom_and_canonical_headers(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    hist_path = tmp_path / "h.csv"
    hold_path = tmp_path / "p.csv"
    io_csv.export_history_csv(hist_path, [_history("2024-01-01")])
    io_csv.export_holdings_csv(hold_path, [_holding("7203")])
    # Excel 文字化け回避のため BOM 付き UTF-8 で書き出す。
    assert hist_path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert hold_path.read_bytes().startswith(b"\xef\xbb\xbf")
    # ヘッダーは内部正規フォーマットと同一（往復可能）。
    hist_header = hist_path.read_text(encoding="utf-8-sig").splitlines()[0]
    hold_header = hold_path.read_text(encoding="utf-8-sig").splitlines()[0]
    assert hist_header == ",".join(HISTORY_FIELDS)
    assert hold_header == ",".join(HOLDINGS_FIELDS)


def test_export_holdings_csv_roundtrips(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "holdings.csv"
    holdings = [
        # 月リストはカンマを含むため、csv のクォート往復もここで確認する。
        # 優待内容もカンマを含み得る自由記述（クォート往復の対象）。
        _holding(
            "7203",
            dividend_months=[6, 12],
            dividend_record_months=[3, 9],
            benefit_months=[3],
            benefit_detail="クオカード1,000円分",
        ),
        _holding("AAPL", currency="USD", account="NISA"),
    ]
    io_csv.export_holdings_csv(target, holdings)
    text = target.read_text(encoding="utf-8-sig")
    assert '"6,12"' in text
    assert '"クオカード1,000円分"' in text
    rows = io_csv._read_csv(target)
    restored = [Holding.from_dict(r) for r in rows]
    assert restored == holdings


def test_write_text_export_has_no_bom_and_overwrites(monkeypatch, tmp_path):
    """Markdown は BOM を付けない（CSV との意図的な差）。上書きし .tmp も残さない。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "out.md"
    io_csv.write_text_export(target, "# 見出し\n本文\n")
    # utf-8-sig にすると1行目の # が見出しとして解釈されないビューアがある。
    assert not target.read_bytes().startswith(b"\xef\xbb\xbf")
    assert target.read_text(encoding="utf-8").startswith("# 見出し")
    # 改行を CRLF へ変換しない（newline="\n" 指定）。
    assert b"\r\n" not in target.read_bytes()

    io_csv.write_text_export(target, "# 別の内容\n")
    assert target.read_text(encoding="utf-8") == "# 別の内容\n"
    assert not (tmp_path / "out.md.tmp").exists()


def test_read_history_csv_skips_blank_record_date(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "history.csv"
    io_csv.export_history_csv(
        target,
        [_history("2024-01-01", total_market_value_jpy=100.0), _history("")],
    )
    loaded = io_csv.read_history_csv(target)
    assert [r.record_date for r in loaded] == ["2024-01-01"]


def test_read_history_csv_normalizes_and_rejects_dates(monkeypatch, tmp_path):
    """Excel 再保存の "2024/1/1" 等を ISO へ正規化し、不正日付の行は除外する。

    正規化を怠ると後段の filter_by_period が date.fromisoformat で ValueError。
    """
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "history.csv"
    rows = [
        {"record_date": "2024/1/1", "total_market_value_jpy": "100.0"},
        {"record_date": "2024-2-3", "total_market_value_jpy": "200.0"},
        {"record_date": "abc", "total_market_value_jpy": "300.0"},  # 不正→除外
    ]
    io_csv._atomic_write(target, rows, HISTORY_FIELDS, backup=False)
    loaded = io_csv.read_history_csv(target)
    assert [r.record_date for r in loaded] == ["2024-01-01", "2024-02-03"]
    # 取り込んだ全日付が ISO として解釈可能であること（後段クラッシュ防止）。
    from datetime import date
    for r in loaded:
        date.fromisoformat(r.record_date)


def test_read_history_csv_wrong_file_yields_empty(monkeypatch, tmp_path):
    """履歴ではないファイル（保有 CSV 等）を選んでも空を返し履歴を壊さない。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "holdings.csv"
    io_csv.export_holdings_csv(target, [_holding("7203")])
    assert io_csv.read_history_csv(target) == []


def test_read_holdings_csv_roundtrips(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "holdings.csv"
    holdings = [_holding("7203"), _holding("AAPL", currency="USD", account="NISA")]
    io_csv.export_holdings_csv(target, holdings)
    assert io_csv.read_holdings_csv(target) == holdings


def test_read_holdings_csv_skips_blank_symbol(monkeypatch, tmp_path):
    """symbol 空の行は除外する。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "holdings.csv"
    io_csv.export_holdings_csv(target, [_holding("7203"), _holding("")])
    loaded = io_csv.read_holdings_csv(target)
    assert [h.symbol for h in loaded] == ["7203"]


def test_read_holdings_csv_rejects_market_data_and_missing_required_columns(
    monkeypatch, tmp_path
):
    """市場データ CSV や履歴 CSV など必須列 symbol/shares/avg_cost を欠くファイルを拒否する。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    market_csv = tmp_path / "market_data.csv"
    market_csv.write_text(
        "symbol,currency,last_price\n7203,JPY,3000\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="shares.*avg_cost"):
        io_csv.read_holdings_csv(market_csv)

    hist_csv = tmp_path / "history.csv"
    io_csv.export_history_csv(hist_csv, [_history("2024-01-01")])
    with pytest.raises(ValueError, match="symbol"):
        io_csv.read_holdings_csv(hist_csv)


@pytest.mark.parametrize(
    ("csv_body", "expected_col", "expected_raw"),
    [
        ("symbol,shares,avg_cost\n7203,abc,1500\n", "shares", "abc"),
        ("symbol,shares,avg_cost\n7203,,1500\n", "shares", ""),
        ("symbol,shares,avg_cost\n7203,-10,1500\n", "shares", "-10"),
        ("symbol,shares,avg_cost\n7203,nan,1500\n", "shares", "nan"),
        ("symbol,shares,avg_cost\n7203,100,inf\n", "avg_cost", "inf"),
        ("symbol,shares,avg_cost\n7203,100,-1\n", "avg_cost", "-1"),
        ("symbol,shares,avg_cost\n7203,100,\"1,500\"\n", "avg_cost", "1,500"),
    ],
)
def test_read_holdings_csv_rejects_invalid_numbers_with_line_col_value(
    monkeypatch, tmp_path, csv_body, expected_col, expected_raw
):
    """非空行の shares/avg_cost が有限・非負でない場合、行番号・列名・元の値を示して拒否する。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    target = tmp_path / "bad.csv"
    target.write_text(csv_body, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        io_csv.read_holdings_csv(target)
    msg = str(exc_info.value)
    assert "2行目" in msg
    assert expected_col in msg
    assert repr(expected_raw) in msg


def test_read_holdings_csv_accepts_legacy_csv_without_optional_columns(
    monkeypatch, tmp_path
):
    """任意列（優待内容・分割反映日・支払月など）が無い旧 CSV は引き続き取り込めること。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    legacy = tmp_path / "legacy.csv"
    legacy.write_text(
        "symbol,name,asset_type,currency,shares,avg_cost,account\n"
        "7203,トヨタ,stock,JPY,100,1500,特定\n"
        "0331418A,eMAXIS Slim,fund,JPY,206.7284,10000,NISA\n",
        encoding="utf-8",
    )
    loaded = io_csv.read_holdings_csv(legacy)
    assert len(loaded) == 2
    assert loaded[0].symbol == "7203"
    assert loaded[0].shares == 100.0
    assert loaded[0].avg_cost == 1500.0
    assert loaded[0].benefit_detail == ""
    assert loaded[0].dividend_record_months == []
    assert loaded[1].symbol == "0331418A"
    assert loaded[1].shares == 206.7284
    assert loaded[1].asset_type == "fund"


# ---- settings.json（集合キー＝従来互換 / callable キー＝ウィンドウ状態） ----


def test_settings_existing_set_keys_roundtrip(monkeypatch, tmp_path):
    """既存の集合キーは従来どおり保存・読込でき、不正値は黙って捨てられる。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(dividend_mode="net", asset_trend_period="1y")
    io_csv.save_settings(dividend_mode="bogus")  # 不正値は上書きされない
    loaded = io_csv.load_settings()
    assert loaded["dividend_mode"] == "net"
    assert loaded["asset_trend_period"] == "1y"


def test_settings_window_geometry_roundtrip(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(window_geometry=[-100, 50, 1180, 760])
    assert io_csv.load_settings()["window_geometry"] == [-100, 50, 1180, 760]


@pytest.mark.parametrize(
    "value",
    [
        [0, 0, 1180],            # 長さ不正
        [0, 0, 1180.0, 760],     # float 混入
        [0, 0, True, 760],       # bool 混入（int のサブクラス）
        [0, 0, 100, 760],        # 幅が下限未満
        [0, 0, 1180, 20000],     # 高さが上限超過
        "0,0,1180,760",          # 型不正
    ],
)
def test_settings_window_geometry_rejects_invalid(monkeypatch, tmp_path, value):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(window_geometry=value)
    assert "window_geometry" not in io_csv.load_settings()


def test_settings_last_tab_rejects_bool_and_out_of_range(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(last_tab=2)
    assert io_csv.load_settings()["last_tab"] == 2
    io_csv.save_settings(last_tab=True)  # bool は拒否（int のサブクラス）
    io_csv.save_settings(last_tab=5)     # 範囲外は拒否（タブは 0〜4 の5枚）
    assert io_csv.load_settings()["last_tab"] == 2
    io_csv.save_settings(last_tab=4)     # 月別配当タブは受理する
    assert io_csv.load_settings()["last_tab"] == 4


def test_settings_monthly_basis_roundtrip(monkeypatch, tmp_path):
    """月別配当の表示基準が往復し、未知の値は拒否されること。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(monthly_basis="record")
    io_csv.save_settings(monthly_basis="ex")
    assert io_csv.load_settings()["monthly_basis"] == "record"


def test_settings_drops_retired_keys(monkeypatch, tmp_path):
    """廃止した設定キーは保存されないこと（並び替えはヘッダクリックのみ、
    取崩の有無は withdrawal_mode が唯一の入口）。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(monthly_sort="asc", income_withdrawal="with")
    loaded = io_csv.load_settings()
    assert "monthly_sort" not in loaded
    assert "income_withdrawal" not in loaded


def test_settings_show_inactive_roundtrip(monkeypatch, tmp_path):
    """無効銘柄の表示トグルが bool として往復し、非 bool は拒否されること。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(show_inactive=True)
    assert io_csv.load_settings()["show_inactive"] is True
    io_csv.save_settings(show_inactive=False)
    assert io_csv.load_settings()["show_inactive"] is False
    io_csv.save_settings(show_inactive="yes")  # 文字列は拒否
    assert io_csv.load_settings()["show_inactive"] is False


def test_settings_theme_roundtrip(monkeypatch, tmp_path):
    """表示テーマが往復し、未知の値は拒否されること（許容値は theme.THEMES）。"""
    from src import theme

    _configure_tmp_dirs(monkeypatch, tmp_path)
    for name in theme.THEMES:
        io_csv.save_settings(theme=name)
        assert io_csv.load_settings()["theme"] == name
    io_csv.save_settings(theme="solarized")  # 未知のテーマは拒否
    assert io_csv.load_settings()["theme"] == theme.THEMES[-1]


def test_settings_fund_share_unit_roundtrip(monkeypatch, tmp_path):
    """投信の口数単位が往復し、未知の値は拒否されること（許容値は calc 側が定義）。"""
    from src.calc import FUND_SHARE_UNITS

    _configure_tmp_dirs(monkeypatch, tmp_path)
    for unit in FUND_SHARE_UNITS:
        io_csv.save_settings(fund_share_unit=unit)
        assert io_csv.load_settings()["fund_share_unit"] == unit
    io_csv.save_settings(fund_share_unit="per100")  # 未知の単位は拒否
    assert io_csv.load_settings()["fund_share_unit"] == FUND_SHARE_UNITS[-1]


def test_export_holdings_csv_keeps_canonical_shares(monkeypatch, tmp_path):
    """エクスポートは shares を保存値（万口単位）のまま出すこと。

    表示単位を掛けて出すと export → import が恒等でなくなり、取り込むたびに
    口数が 1万倍ずれる（エラーは出ない）。
    """
    _configure_tmp_dirs(monkeypatch, tmp_path)
    holding = _holding("JP90C000H1T1", asset_type="fund", shares=206.7284)
    path = tmp_path / "export.csv"
    io_csv.export_holdings_csv(path, [holding])
    assert io_csv.read_holdings_csv(path)[0].shares == 206.7284


def test_settings_pie_threshold_and_column_widths(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(
        pie_threshold_asset=2.5,
        pie_threshold_income=0,
        column_widths_price=[60, 180, 70],
    )
    loaded = io_csv.load_settings()
    assert loaded["pie_threshold_asset"] == 2.5
    assert loaded["pie_threshold_income"] == 0
    assert loaded["column_widths_price"] == [60, 180, 70]
    io_csv.save_settings(pie_threshold_asset=25)      # 上限超過は拒否
    io_csv.save_settings(column_widths_price=[])      # 空リストは拒否
    io_csv.save_settings(column_widths_income=[5000])  # 上限超過は拒否
    loaded = io_csv.load_settings()
    assert loaded["pie_threshold_asset"] == 2.5
    assert loaded["column_widths_price"] == [60, 180, 70]
    assert "column_widths_income" not in loaded


def test_settings_load_drops_invalid_values(monkeypatch, tmp_path):
    """JSON を直接編集して不正値が紛れても、妥当なキーだけ採用される。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    (tmp_path / "settings.json").write_text(
        json.dumps({
            "dividend_mode": "net",
            "window_geometry": [0, 0, 1180, 760],
            "last_tab": "2",                # 文字列は拒否
            "asset_chart_type": ["pie"],    # 非ハッシュ値でも全体を壊さない
            "unknown_key": 123,             # 未知キーは無視
        }),
        encoding="utf-8",
    )
    loaded = io_csv.load_settings()
    assert loaded == {"dividend_mode": "net", "window_geometry": [0, 0, 1180, 760]}


def test_settings_asset_scope_roundtrip(monkeypatch, tmp_path):
    """表示対象の資産が往復し、未知・未正規化の値は拒否されること。

    空は「優待のみ」（資産を全部外して優待だけを選んだ状態）として保存できる。
    """
    from src import calc

    _configure_tmp_dirs(monkeypatch, tmp_path)
    for scope in ([], ["jp_stock"], ["jp_stock", "fund"], list(calc.ASSET_CLASSES)):
        io_csv.save_settings(asset_scope=scope)
        assert io_csv.load_settings()["asset_scope"] == scope
    for bad in (["bond"], ["fund", "jp_stock"], ["fund", "fund"], "fund"):
        io_csv.save_settings(asset_scope=bad)  # 拒否されて前の値が残る
        assert io_csv.load_settings()["asset_scope"] == list(calc.ASSET_CLASSES)


def test_settings_drop_retired_yield_scope(monkeypatch, tmp_path):
    """廃止した yield_scope は読んでも捨てる（古い settings.json でも起動できる）。"""
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.SETTINGS_PATH.write_text(
        '{"yield_scope": "ex_fund", "theme": "light"}', encoding="utf-8"
    )
    assert io_csv.load_settings() == {"theme": "light"}

def test_settings_unknown_key_not_saved(monkeypatch, tmp_path):
    _configure_tmp_dirs(monkeypatch, tmp_path)
    io_csv.save_settings(unknown_key="x", dividend_mode="gross")
    raw = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert "unknown_key" not in raw
    assert raw["dividend_mode"] == "gross"


# ---- データフォルダの切替 ----


@pytest.fixture
def restore_data_dir():
    """set_data_dir がモジュールグローバルを書き換えるため、テスト後に戻す。"""
    original = io_csv.DATA_DIR
    yield
    io_csv.set_data_dir(original, persist=False)


def _path_globals() -> dict[str, Path]:
    """io_csv が持つデータフォルダ配下のパス（*_DIR / *_PATH）を集める。"""
    return {
        name: value
        for name, value in vars(io_csv).items()
        if isinstance(value, Path) and (name.endswith("_DIR") or name.endswith("_PATH"))
    }


def test_set_data_dir_moves_every_path(restore_data_dir, tmp_path):
    """データフォルダを切り替えたら全てのパスが新フォルダ配下へ移ること。

    新しいファイルを足して _DERIVED_PATHS への追加を忘れると、そのファイルだけ
    旧フォルダを読み書きし続ける（エラーは出ない）。ここで丸ごと固定する。
    """
    target = tmp_path / "new data"
    returned = io_csv.set_data_dir(target, persist=False)
    assert returned == target
    assert target.is_dir(), "フォルダが作られていない"
    assert io_csv.DATA_DIR == target
    for name, value in _path_globals().items():
        assert value == target or value.parent == target, f"{name} が旧フォルダのまま: {value}"


def test_set_data_dir_persists_via_app_config(monkeypatch, restore_data_dir, tmp_path):
    """persist=True は app_config へ保存し、persist=False は保存しないこと。"""
    saved: list[str] = []
    monkeypatch.setattr(io_csv.app_config, "save_data_dir", lambda p: saved.append(str(p)))
    io_csv.set_data_dir(tmp_path / "kept", persist=True)
    assert saved == [str(tmp_path / "kept")]
    io_csv.set_data_dir(tmp_path / "quiet", persist=False)
    assert len(saved) == 1, "persist=False で保存されている"


def test_set_data_dir_does_not_switch_when_persist_fails(monkeypatch, restore_data_dir, tmp_path):
    """設定の保存に失敗したらパスを張り替えない（次回起動で戻る半端な状態を作らない）。"""
    before = io_csv.DATA_DIR

    def boom(_path):
        raise OSError("設定を保存できません")

    monkeypatch.setattr(io_csv.app_config, "save_data_dir", boom)
    with pytest.raises(OSError):
        io_csv.set_data_dir(tmp_path / "unsaved", persist=True)
    assert io_csv.DATA_DIR == before
    assert io_csv.HOLDINGS_PATH.parent == before


def test_copy_data_files_never_overwrites(tmp_path):
    """データ CSV をコピーするが、行き先に同名があれば触らないこと。"""
    src = tmp_path / "src"
    src.mkdir()
    for name in ("holdings.csv", "market_data.csv", "history.csv"):
        (src / name).write_text(f"from-src:{name}", encoding="utf-8")
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "history.csv").write_text("keep-me", encoding="utf-8")

    copied = io_csv.copy_data_files(src, dst)
    assert sorted(copied) == ["holdings.csv", "market_data.csv"]
    assert (dst / "holdings.csv").read_text(encoding="utf-8") == "from-src:holdings.csv"
    assert (dst / "history.csv").read_text(encoding="utf-8") == "keep-me"
    assert not (dst / "fx.csv").exists(), "元に無いファイルを作っている"


def test_copy_data_files_skips_settings(tmp_path):
    """settings.json（ウィンドウ状態）はデータではないのでコピー対象外。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "holdings.csv").write_text("x", encoding="utf-8")
    (src / "settings.json").write_text("{}", encoding="utf-8")
    dst = tmp_path / "dst"
    copied = io_csv.copy_data_files(src, dst)
    assert copied == ["holdings.csv"]
    assert not (dst / "settings.json").exists()


def test_restore_data_dir_restores_every_path_and_config(
    monkeypatch, restore_data_dir, tmp_path
):
    """restore_data_dir が DATA_DIR・全 _DERIVED_PATHS・app_config を旧フォルダへ戻すこと。"""
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    old_dir.mkdir()
    new_dir.mkdir()
    saved: list[str] = []
    monkeypatch.setattr(
        io_csv.app_config, "save_data_dir", lambda p: saved.append(str(p))
    )

    io_csv.set_data_dir(new_dir, persist=True)
    assert io_csv.DATA_DIR == new_dir
    assert saved[-1] == str(new_dir)

    io_csv.restore_data_dir(old_dir, persist=True)
    assert io_csv.DATA_DIR == old_dir
    for name, value in _path_globals().items():
        assert value == old_dir or value.parent == old_dir, f"{name}: {value}"
    assert saved[-1] == str(old_dir)

