from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .models import ASSET_CLASSES, FXRate, Holding, MarketData
from .splits import applied_splits, pending_splits
from .utils import safe_float


@dataclass
class Summary:
    total_book_value_jpy: float | None
    total_market_value_jpy: float | None
    total_dividend_jpy: float | None
    total_benefit_jpy: float | None
    total_numerator_jpy: float | None
    yield_on_cost: float | None
    yield_on_value: float | None
    total_profit_jpy: float | None
    profit_rate: float | None
    missing_market_value_count: int


# ---- 資産クラス（表示対象の切替） ----
#
# 日本株 / 米国株 / 投信の任意の組み合わせで画面を絞る。分類はここの1関数だけで
# 決める（表示層・履歴・出力で書き写すと、同じ銘柄がタブによって別クラスになる）。
# 資産種別に ETF が無いため、国内 ETF は日本株・米国 ETF は米国株に入る。
ASSET_CLASS_LABELS = {"jp_stock": "日本株", "us_stock": "米国株", "fund": "投信"}
DEFAULT_ASSET_SCOPE: tuple[str, ...] = ASSET_CLASSES
# 全クラス選択時の表示名（ステータスバー・通知・注記で使う。3つ並べると長い）。
ASSET_SCOPE_ALL_LABEL = "全て"


def asset_class(asset_type: str | None, currency: str | None) -> str:
    """銘柄の資産クラスを返す。必ず ASSET_CLASSES のどれかになる。

    投信を**先に**判定する——通貨から見ると USD 建ての投信が米国株に入る。
    JPY / USD 以外の通貨の株式も日本株へ落とし、どのクラスにも属さない銘柄を
    作らない（作ると全クラスを選んでも合計と一致しなくなる）。
    """
    if asset_type == "fund":
        return "fund"
    return "us_stock" if currency == "USD" else "jp_stock"


def normalize_asset_scope(value: object) -> tuple[str, ...] | None:
    """設定値（リスト）を ASSET_CLASSES の順の重複なしタプルへ正規化する。

    未知のクラスを含む・リストでない場合は None（呼び出し側が既定へ戻す）。
    空は () を返す——「優待だけ」を選んだ状態として有効。ただし優待も外れて
    いると全画面が空になり戻し方が分からないので、その組み合わせは呼び出し側
    （is_valid_selection）で弾く。
    """
    if not isinstance(value, (list, tuple)):
        return None
    if not all(isinstance(v, str) and v in ASSET_CLASSES for v in value):
        return None
    return tuple(cls for cls in ASSET_CLASSES if cls in value)


def is_all_asset_scope(scope: Iterable[str]) -> bool:
    return set(scope) >= set(ASSET_CLASSES)


def is_valid_selection(scope: Iterable[str], with_benefit: bool) -> bool:
    """「対象」の4つ（資産3クラス＋優待）のうち1つ以上が選ばれているか。

    全部外すと全画面が空になり、しかも戻し方が分からない。資産を全部外して
    優待だけを選ぶのは有効（優待のある銘柄だけを見る）。
    """
    return bool(set(scope)) or with_benefit


def asset_scope_label(scope: Iterable[str], with_benefit: bool = False) -> str:
    """表示対象の短い名前（例: 「全て」「日本株・投信」「米国株＋優待」「優待のみ」）。

    資産を絞って優待を選んでいるときは「＋優待」を付ける——選んでいない資産の
    優待銘柄も一覧と集計に入るので、付けないと行や KPI が資産名と合わない。
    """
    selected = [cls for cls in ASSET_CLASSES if cls in set(scope)]
    if len(selected) == len(ASSET_CLASSES):
        return ASSET_SCOPE_ALL_LABEL
    if not selected:
        return "優待のみ" if with_benefit else ""
    label = "・".join(ASSET_CLASS_LABELS[cls] for cls in selected)
    return label + "＋優待" if with_benefit else label


def has_benefit(holding: Holding) -> bool:
    """優待のある銘柄か（優待を選んでいるとき、資産の選択に関係なく対象に入る）。"""
    return (safe_float(holding.annual_benefit_jpy) or 0.0) > 0


def scope_holdings(
    holdings: Iterable[Holding],
    scope: Iterable[str],
    include_inactive: bool = False,
    with_benefit: bool = False,
) -> list[tuple[int, Holding]]:
    """表示対象の (holdings 内のインデックス, Holding) を元の順序で返す。

    compute_rows へ渡す保有と、表示行 ↔ 保有の対応（row_holding_indices）を
    **必ずこの1関数から**作ること。インデックスだけ別の条件で組むと、編集・削除
    が別の銘柄に当たる（エラーは出ない）。

    with_benefit=True（ツールバーの「優待」）なら、選んでいない資産の銘柄でも
    優待があれば含める。その行の配当は数えないので、compute_rows へは
    dividend_scope=scope を併せて渡すこと（渡さないと、外した資産の配当が混ざる）。
    """
    wanted = set(scope)
    return [
        (i, h)
        for i, h in enumerate(holdings)
        if (h.active or include_inactive)
        and (
            asset_class(h.asset_type, h.currency) in wanted
            or (with_benefit and has_benefit(h))
        )
    ]


# ---- 利回り ----
#
# 優待を分子に含めているときの接尾辞。優待スイッチは KPI カード・両テーブル・
# Markdown の利回りに効くので、付けないと同じ「簿価利回り」が別定義のまま変わる
# （月別タブが「＋優待」を足すのと同じ言い回し）。gui と md_export の双方が
# ここを読む——表示層に書き写すと片方だけ変わる。
YIELD_BENEFIT_SUFFIX = "＋優待"


def _numerator(dividend: float | None, benefit: float | None) -> float | None:
    """利回りの分子（配当＋優待）。両方とも未知なら None（0 に潰さない）。"""
    if dividend is None and benefit is None:
        return None
    return (dividend or 0.0) + (benefit or 0.0)


def _yield_pair(
    numerator: float | None, book: float | None, market: float | None
) -> tuple[float | None, float | None]:
    """(簿価利回り, 時価利回り)。分母が未知か 0 なら None（0% にしない）。

    行・全体・優待あり/なしの全通りがこの1式を通る。式を書き写すと、
    どれか1つだけ古い定義のまま残ってもエラーが出ない。
    """
    return (
        numerator / book if numerator is not None and book else None,
        numerator / market if numerator is not None and market else None,
    )


def summary_yields(
    summary: Summary, with_benefit: bool = True
) -> tuple[float | None, float | None]:
    """(簿価利回り, 時価利回り) を優待の有無に応じて返す。

    Summary が持つ合計から組み直すので、優待込み/なしのフィールドを増やさずに
    済む。表示側（gui / md_export）が同じ分岐を二重に書かないための唯一の入口。
    集計対象（資産クラス）は compute_rows へ渡す保有の側で絞る（scope_holdings）。
    """
    return _yield_pair(
        _numerator(
            summary.total_dividend_jpy,
            summary.total_benefit_jpy if with_benefit else None,
        ),
        summary.total_book_value_jpy,
        summary.total_market_value_jpy,
    )


def row_yield_keys(with_benefit: bool) -> tuple[str, str]:
    """行テーブル用の (簿価利回り, 時価利回り) の row キー。

    優待を含めない表示では配当だけを分子にした列へ差し替える。行の値を
    表示側で作り直さず、compute_rows が両方を載せて表示側はキーを選ぶだけにする。
    """
    if with_benefit:
        return "yield_on_cost", "yield_on_value"
    return "yield_on_cost_div_only", "yield_on_value_div_only"


@dataclass
class _Totals:
    """集計の途中経過（all-or-nothing の判定を含む導出式の置き場）。

    損益（profit）は compute_rows 側のローカル変数のまま。
    """

    active_count: int = 0
    sum_book: float = 0.0
    known_book: int = 0
    sum_market: float = 0.0
    known_market: int = 0
    sum_dividend: float = 0.0
    known_dividend: int = 0
    # 配当を数えない行（選んでいない資産の優待銘柄）の件数。全行がこれなら
    # 配当は「不明」ではなく 0（銘柄の無いクラスを 0 で記録する履歴と揃える）。
    excluded_dividend: int = 0
    sum_benefit: float = 0.0

    def add(
        self,
        book_value_jpy: float | None,
        market_value_jpy: float | None,
        annual_dividend_jpy: float | None,
        benefit_jpy: float,
        dividend_excluded: bool = False,
    ) -> None:
        self.active_count += 1
        if dividend_excluded:
            self.excluded_dividend += 1
        if book_value_jpy is not None:
            self.sum_book += book_value_jpy
            self.known_book += 1
        if market_value_jpy is not None:
            self.sum_market += market_value_jpy
            self.known_market += 1
        if annual_dividend_jpy is not None:
            self.sum_dividend += annual_dividend_jpy
            self.known_dividend += 1
        self.sum_benefit += benefit_jpy

    @property
    def book(self) -> float | None:
        # 1件でも欠けたら None（all-or-nothing）。母数は渡された有効銘柄の件数。
        if self.active_count > 0 and self.known_book == self.active_count:
            return self.sum_book
        return None

    @property
    def market(self) -> float | None:
        if self.active_count > 0 and self.known_market == self.active_count:
            return self.sum_market
        return None

    @property
    def dividend(self) -> float | None:
        if self.known_dividend > 0:
            return self.sum_dividend
        if self.active_count > 0 and self.excluded_dividend == self.active_count:
            return 0.0
        return None

    @property
    def benefit(self) -> float | None:
        return self.sum_benefit if self.sum_benefit > 0 else None

    @property
    def numerator(self) -> float | None:
        return _numerator(self.dividend, self.benefit)

    def yields(self) -> tuple[float | None, float | None]:
        return _yield_pair(self.numerator, self.book, self.market)


# ---- 投資信託の口数単位（表示・入力の変換のみ） ----
#
# 日本の投信の基準価額は「1万口あたり」なので、CSV の shares は口数 ÷ 10,000 を
# 正とする（この意味論は設定で変えない）。設定 fund_share_unit が変えるのは
# **表示と入力欄だけ**で、保存値の意味は不変＝compute_rows の掛け算
# （shares × 単価 / shares × 配当単価）は一切変わらない。ここを「1口単位で
# 保存する」設計にすると、設定を切り替えた瞬間に既存の holdings.csv が 1万倍
# ずれて読まれる（エラーは出ない）。
FUND_SHARE_UNITS = ("per10k", "per1")
DEFAULT_FUND_SHARE_UNIT = "per10k"
FUND_SHARE_UNIT_LABELS = {
    "per10k": "1万口単位（口数 ÷ 10,000 を入力）",
    "per1": "1口単位（口数をそのまま入力）",
}
# 表の「株数」列のヘッダ。どちらのモードでも投信の単位を明示する
# （片方だけ書くと、既定のまま使っている人には単位の手掛かりが無い）。
FUND_SHARE_UNIT_COLUMN_LABELS = {
    "per10k": "株数(投信:万口)",
    "per1": "株数(投信:口数)",
}
_FUND_SHARE_UNIT_FACTOR = 10000.0


def fund_share_factor(asset_type: str | None, unit: str | None) -> float:
    """保存値 → 表示値の倍率を返す。投信かつ 1口単位のときだけ 10,000。

    株式・ETF の株数は単位の指定に関わらず 1 倍（口数の概念が無い）。
    """
    if asset_type == "fund" and unit == "per1":
        return _FUND_SHARE_UNIT_FACTOR
    return 1.0


def to_display_shares(
    shares: float | None, asset_type: str | None, unit: str | None
) -> float | None:
    """CSV の shares（万口単位）を、表示・入力欄で見せる値へ変換する。"""
    if shares is None:
        return None
    factor = fund_share_factor(asset_type, unit)
    if factor == 1.0:
        return shares
    # 206.7284 × 10000 が 2067283.9999999998 にならないよう丸める。
    return round(shares * factor, 6)


def from_display_shares(
    value: float, asset_type: str | None, unit: str | None
) -> float:
    """入力欄の値を CSV の shares（万口単位）へ戻す。

    to_display_shares と往復して元へ戻る必要がある（編集ダイアログを開いて
    そのまま保存しただけで CSV の数字が変わってはいけない）。
    """
    factor = fund_share_factor(asset_type, unit)
    if factor == 1.0:
        return value
    return round(value / factor, 10)


def format_shares(
    shares: float | None, asset_type: str | None, unit: str | None
) -> str:
    """入力欄へ入れる文字列。末尾の余分な 0 と小数点を落とす。

    str(float) をそのまま使うと 1口単位で 2067284.0000000002 のような値が
    入力欄へ出る（そのまま保存すると CSV の数字が微妙に変わる）。
    """
    value = to_display_shares(shares, asset_type, unit)
    if value is None:
        return ""
    text = f"{value:.6f}".rstrip("0").rstrip(".") or "0"
    if float(text) != value:
        # 6桁に収まらない値（口未満の端数を持つ投信など）は丸めずそのまま出す。
        # 桁を落とすと「開いて保存しただけ」で保有数が減る。
        return repr(value)
    return text


_DEFAULT_TAX_RATE = 0.20315  # 日本の源泉税率（所得税15.315% + 住民税5%）
# 米国株の配当は日米租税条約により米国側で 10% 源泉徴収される。NISA は国内が
# 非課税＝外国税額控除に充てる国内税額が無いため、この 10% は引かれたまま残る。
# よって NISA でも USD 建て（米国上場）銘柄の税引後は 0% ではなくこの率を使う。
_US_WITHHOLDING_RATE = 0.10
# 課税口座（特定・一般）の米国株は、米国 10% を引いた「残額」に国内 20.315% が
# 課される二段構えなので、合成税率は単純加算（30.315%）ではなく
# 1-(1-0.10)(1-0.20315) ≒ 28.2835%。確定申告の外国税額控除で米国分の一部を
# 取り戻せる場合があるが、還付額は他の所得に依存して一意に決まらないため、
# ここでは「取り戻さない場合」＝源泉徴収されたままの額を税引後として表示する。
_US_TAXABLE_COMBINED_RATE = 1.0 - (1.0 - _US_WITHHOLDING_RATE) * (1.0 - _DEFAULT_TAX_RATE)

# 口座名の全角英字を半角へ畳むための変換表（"ＮＩＳＡ" → "NISA"）。
_NISA_TRANS = str.maketrans("ＮＩＳＡｎｉｓａ", "NISANISA")


def is_nisa_account(account: str | None) -> bool:
    """口座名が NISA 口座を指すかを判定する。

    account はモデル・CSV 上は自由文字列のまま（手編集した値も保持する方針）
    なので、選択肢の "NISA（成長）" / "NISA（積立）" / "旧NISA" だけでなく
    "つみたてNISA" や全角 "ＮＩＳＡ"、小文字 "nisa" も拾えるよう、全角を畳んで
    大文字化した部分一致で判定する。
    """
    if not account:
        return False
    return "NISA" in account.translate(_NISA_TRANS).upper()


def default_tax_rate(account: str | None, currency: str) -> float:
    """口座と通貨から税引後計算の既定源泉税率を導く。

    JPY: NISA=0% / 課税口座=20.315%。
    USD: NISA=10%（米国源泉のみ）/ 課税口座=約28.2835%（米国10%＋国内20.315%の
    二段課税。定数のコメント参照）。
    """
    if currency == "USD":
        return (
            _US_WITHHOLDING_RATE
            if is_nisa_account(account)
            else _US_TAXABLE_COMBINED_RATE
        )
    return 0.0 if is_nisa_account(account) else _DEFAULT_TAX_RATE


def resolve_tax_rate(holding: Holding) -> float:
    """銘柄に適用する源泉税率を決める（銘柄ごとの明示指定 > 口座・通貨の自動判定）。"""
    if holding.tax_rate is not None:
        return holding.tax_rate
    return default_tax_rate(holding.account, holding.currency)


def _pick_div_ps(
    holding: Holding, market: MarketData | None, mode: str
) -> float | None:
    if mode == "net":
        override = holding.annual_div_ps_net_override
        market_value = market.annual_div_ps_net if market else None
        result = override if override is not None else market_value
        # override も market_data もない場合は gross から源泉税率で自動計算
        if result is None:
            # 0.0 の明示上書きを尊重するため None 判定でフォールバックする。
            gross = holding.annual_div_ps_gross_override
            if gross is None:
                gross = market.annual_div_ps_gross if market else None
            if gross is not None:
                result = gross * (1.0 - resolve_tax_rate(holding))
    else:
        override = holding.annual_div_ps_gross_override
        market_value = market.annual_div_ps_gross if market else None
        result = override if override is not None else market_value
    # 無分配ファンドは N/A ではなく 0 として扱う
    if result is None and holding.asset_type == "fund":
        return 0.0
    return result


# 権利落ち月から支払月までのラグ（月数）。JPY 建ての株式は権利確定
# から支払まで概ね3ヶ月（3月末権利→6月下旬、9月末権利→12月）。USD 建ては yfinance
# の ex-date と実支払日がほぼ同月に収まるため 0。
#
# いずれも推定である点に注意。実支払日を持つ info["dividendDate"] は日本株では常に
# None を返し、ETF は quoteSummary が 404 を返すため、yfinance から支払日そのものを
# 取ることはできない（実測で確認済み）。
_PAYMENT_LAG_MONTHS = {"JPY": 3, "USD": 0}
# 国内 ETF は決算日の約40日後に分配金を払う（1/7 決算 → 2月中旬）ので翌月。株式と
# 同じ +3ヶ月にすると、年4回分配（1・4・7・10月）は支払月が確定月と同じ並びになり、
# 1回分ずれた金額が尤もらしく並ぶ。
_JP_ETF_PAYMENT_LAG_MONTHS = 1


def is_jp_etf(currency: str, market: MarketData | None) -> bool:
    """円建ての ETF か。asset_type は ETF も "stock" なので、取得した種別で見分ける。"""
    return (
        currency == "JPY" and market is not None and market.instrument_type == "ETF"
    )


def payment_lag_months(currency: str, market: MarketData | None = None) -> int:
    """確定月（権利落ち月）から支払月までのラグ（月数）。"""
    if is_jp_etf(currency, market):
        return _JP_ETF_PAYMENT_LAG_MONTHS
    return _PAYMENT_LAG_MONTHS.get(currency, 0)


def shift_ex_month_to_payment(
    month: int, currency: str, market: MarketData | None = None
) -> int:
    """権利落ち月から支払月を推定する（1〜12。12月を越えたら翌年へ回り込む）。"""
    lag = payment_lag_months(currency, market)
    return (month - 1 + lag) % 12 + 1


# 月別配当の表示基準（設定 "monthly_basis" の許容値）。payment = 配当支払月（既定）、
# record = 配当確定月。
MONTHLY_BASES = ("payment", "record")
DEFAULT_MONTHLY_BASIS = "payment"


def _even_month_ratios(months: Iterable[int], shift: int = 0) -> dict[int, float]:
    """手動指定の月を shift ヶ月ずらして等分する（年をまたいだら回り込む）。"""
    shifted = sorted((month - 1 + shift) % 12 + 1 for month in months)
    return {month: 1.0 / len(shifted) for month in shifted}


def _manual_lag(holding: Holding, market: MarketData | None) -> int:
    """手動指定の月からもう一方の月を導くときのラグ（確定月 → 支払月の月数）。

    投信は 0。取崩には権利確定が無く、3ヶ月ずらすと意味の無い月になる。
    """
    if holding.asset_type == "fund":
        return 0
    return payment_lag_months(holding.currency, market)


def resolve_record_month_ratios(
    holding: Holding, market: MarketData | None
) -> dict[int, float] | None:
    """配当確定月ごとの配分比率（合計 1.0）を返す。決まらなければ None。

    優先順位は「確定月の手動指定 → 権利落ち月の実績 → 支払月の手動指定から逆算」。
    実績の権利落ち月は権利確定月とほぼ同じ月なのでそのまま使う（推定）。支払月から
    の逆算が最後なのは、観測値がある銘柄で推定を優先しないため。逆算を省くと、
    実績の無い銘柄だけ確定月表示で月不明へ落ち、基準の切替で棒の合計が変わる。
    """
    if holding.dividend_record_months:
        return _even_month_ratios(holding.dividend_record_months)
    ex_ratios = market.div_ex_month_ratios if market else None
    if ex_ratios:
        return dict(sorted(ex_ratios.items()))
    if holding.dividend_months:
        return _even_month_ratios(holding.dividend_months, -_manual_lag(holding, market))
    return None


def resolve_payment_month_ratios(
    holding: Holding, market: MarketData | None
) -> dict[int, float] | None:
    """支払月ごとの配分比率（合計 1.0）を返す。決まらなければ None。

    優先順位は「支払月の手動指定 → 確定月の手動指定＋ラグ → market_data → 無し」。
    確定月を手で直した銘柄は、自動の支払月もその確定月から推定し直す。

    holding.dividend_months は**支払月そのもの**（ユーザーが「6月に入金される」と
    入力した値）なので月をずらさない。ずらすと手動入力が3ヶ月後ろへ動き、エラーも
    出ないまま尤もらしい誤ったグラフになる。比率を表現できない入力なので等分する。

    market.div_ex_month_ratios は**権利落ち月**なので支払月へシフトする。シフトで
    同じ月へ落ちた比率は合算し、合計 1.0 へ正規化し直す。
    """
    if holding.dividend_months:
        return _even_month_ratios(holding.dividend_months)
    if holding.dividend_record_months:
        return _even_month_ratios(
            holding.dividend_record_months, _manual_lag(holding, market)
        )

    ex_ratios = market.div_ex_month_ratios if market else None
    if not ex_ratios:
        return None
    shifted: dict[int, float] = {}
    for month, ratio in ex_ratios.items():
        pay_month = shift_ex_month_to_payment(month, holding.currency, market)
        shifted[pay_month] = shifted.get(pay_month, 0.0) + ratio
    total = sum(shifted.values())
    if total <= 0:
        return None
    return {month: ratio / total for month, ratio in sorted(shifted.items())}


def resolve_benefit_months(holding: Holding) -> list[int]:
    """優待の受取月。自動判定の材料が無いため銘柄の手動設定のみを見る。"""
    return list(holding.benefit_months)


def _to_jpy(value: float | None, currency: str, fx_rate: float | None) -> float | None:
    if value is None:
        return None
    if currency == "JPY":
        return value
    if currency == "USD" and fx_rate:
        return value * fx_rate
    return None


def compute_rows(
    holdings: Iterable[Holding],
    market_map: dict[str, MarketData],
    fx_rate: float | None,
    mode: str,
    withdrawal_mode: str | None = None,
    include_inactive: bool = False,
    dividend_scope: Iterable[str] | None = None,
) -> tuple[list[dict[str, float | str | None]], Summary]:
    """保有銘柄ごとの表示用 dict 列と、集計済み Summary を返す。

    dividend_scope（資産クラスの集合）を渡すと、そこに入らない銘柄の配当
    （取崩モードの取崩収入を含む）を数えない。scope_holdings(with_benefit=True)
    が加えた「選んでいない資産の優待銘柄」用で、評価額・簿価・損益・優待は数え、
    利回りは優待だけを分子にする。行には dividend_excluded=True と
    annual_dividend_jpy=None を載せる（0 にすると表に ¥0 が出て、配当の無い銘柄に
    見える）。None（既定）なら従来どおり全銘柄の配当を数える。

    include_inactive=True のとき active=False の銘柄も rows へ（元の順序のまま）
    含めるが、Summary の集計には一切加算しない（無効銘柄は集計対象外という
    意味論を保つ）。既定の False では従来どおり無効銘柄を完全に読み飛ばすため、
    既存の呼び出し側（履歴スナップショット）の結果は変わらない。
    """
    rows: list[dict[str, float | str | None]] = []
    totals = _Totals()
    dividend_classes = set(dividend_scope) if dividend_scope is not None else None
    sum_profit = 0.0
    known_profit_count = 0

    for holding in holdings:
        if not holding.active and not include_inactive:
            continue
        is_active = holding.active
        market = market_map.get(holding.symbol)
        div_ps = _pick_div_ps(holding, market, mode)
        annual_dividend = holding.shares * div_ps if div_ps is not None else None
        annual_dividend_jpy = _to_jpy(annual_dividend, holding.currency, fx_rate)

        book_value_ccy = holding.shares * holding.avg_cost
        book_value_jpy = _to_jpy(book_value_ccy, holding.currency, fx_rate)

        last_price = market.last_price if market else None
        market_value_ccy = (
            holding.shares * last_price if last_price is not None else None
        )
        market_value_jpy = _to_jpy(market_value_ccy, holding.currency, fx_rate)

        is_fund = holding.asset_type == "fund"
        # yfinance で価格が取れないファンドは取得単価をフォールバック価格として使用
        if is_fund and last_price is None:
            market_value_jpy = _to_jpy(
                holding.shares * holding.avg_cost, holding.currency, fx_rate
            )

        # 取り崩しモード：ファンド銘柄の annual_dividend_jpy を取り崩し額で上書き
        if is_fund and withdrawal_mode == "fixed":
            annual_dividend_jpy = holding.withdrawal_fixed_jpy or 0.0
        elif is_fund and withdrawal_mode == "rate":
            if market_value_jpy is not None and holding.withdrawal_rate is not None:
                annual_dividend_jpy = market_value_jpy * holding.withdrawal_rate
            else:
                annual_dividend_jpy = None

        # 取崩の上書きより後で外す（前で外すと、選んでいない投信の取崩額が漏れる）。
        dividend_excluded = (
            dividend_classes is not None
            and asset_class(holding.asset_type, holding.currency) not in dividend_classes
        )
        if dividend_excluded:
            div_ps = None
            annual_dividend_jpy = None

        benefit_jpy = holding.annual_benefit_jpy
        numerator_jpy = None
        if annual_dividend_jpy is not None:
            numerator_jpy = annual_dividend_jpy + benefit_jpy
        elif benefit_jpy:
            numerator_jpy = benefit_jpy

        yield_on_cost, yield_on_value = _yield_pair(
            numerator_jpy, book_value_jpy, market_value_jpy
        )
        # 優待を含めない表示用。行を表示側で計算し直さず、両方を載せてキーで選ばせる
        # （row_yield_keys が唯一の対応表）。
        yield_on_cost_div_only, yield_on_value_div_only = _yield_pair(
            annual_dividend_jpy, book_value_jpy, market_value_jpy
        )
        profit_jpy = None
        profit_rate = None
        if market_value_jpy is not None and book_value_jpy is not None:
            profit_jpy = market_value_jpy - book_value_jpy
            if book_value_jpy != 0:
                profit_rate = profit_jpy / book_value_jpy

        rows.append(
            {
                "symbol": holding.symbol,
                "name": holding.name,
                # 同一 symbol が複数行（複数口座・取得単価）になり得るため、
                # 表示側が行を判別できるよう口座・資産種別も返す。
                "account": holding.account,
                "asset_type": holding.asset_type,
                "active": is_active,
                "shares": holding.shares,
                "currency": holding.currency,
                "avg_cost": holding.avg_cost,
                "last_price": last_price,
                "annual_div_ps": div_ps,
                "annual_dividend_jpy": annual_dividend_jpy,
                # 選んでいない資産の優待銘柄で、配当を数えていない行（表示は「対象外」）。
                "dividend_excluded": dividend_excluded,
                "annual_benefit_jpy": benefit_jpy,
                # 配当（取崩モードでは取崩収入）＋優待。Summary.total_numerator_jpy の
                # 行版なので、片方の数え方を変えたらもう片方も必ず合わせること
                # （配当タブの構成グラフはこの列を使い、中央/合計が KPI カードと
                # 一致することを前提にしている）。
                "annual_dividend_with_benefit_jpy": numerator_jpy,
                "book_value_jpy": book_value_jpy,
                "market_value_jpy": market_value_jpy,
                "yield_on_cost": yield_on_cost,
                "yield_on_value": yield_on_value,
                "yield_on_cost_div_only": yield_on_cost_div_only,
                "yield_on_value_div_only": yield_on_value_div_only,
                "profit_jpy": profit_jpy,
                "profit_rate": profit_rate,
                "div_forecast_as_of": holding.div_forecast_as_of_override
                or (market.div_forecast_as_of if market else None),
                # 月別ビュー用。年額と月配分の両方を1箇所で解決するため row へ載せる
                # （別関数へ holdings と market_map を渡し直すと _pick_div_ps と同じ
                # 解決を calc の外へ二重実装することになる）。
                "dividend_month_ratios": resolve_payment_month_ratios(holding, market),
                "dividend_months_manual": bool(holding.dividend_months),
                # 上の2つは支払月、こちらは確定月（monthly_breakdown の basis で選ぶ）。
                "dividend_record_month_ratios": resolve_record_month_ratios(
                    holding, market
                ),
                "dividend_record_months_manual": bool(holding.dividend_record_months),
                "benefit_months": resolve_benefit_months(holding),
                # 優待内容（自由記述）。金額だけでは何の優待か分からないので
                # 表示側が金額の隣に出せるよう row へ載せる。
                "benefit_detail": holding.benefit_detail,
                # 株数・取得単価へ未反映の株式分割 [(ISO 日付, 比率)]。無ければ空。
                # 判定は splits.pending_splits の1箇所（表示側で計算し直さない）。
                # 数値そのものは補正しない——補正は利用者が押したときだけ書き換える。
                "pending_splits": pending_splits(holding, market),
                # 直近に反映済みにした分割（一覧へ「完了」表示で残す）。未反映と同じく
                # 判定は splits の1箇所。数値は変えない。
                "applied_splits": applied_splits(holding, market),
            }
        )

        # 無効銘柄は行として返しても集計には一切加算しない（集計対象外の意味論）。
        if not is_active:
            continue
        totals.add(
            book_value_jpy, market_value_jpy, annual_dividend_jpy, benefit_jpy,
            dividend_excluded=dividend_excluded,
        )
        if profit_jpy is not None:
            sum_profit += profit_jpy
            known_profit_count += 1

    total_book = totals.book
    yield_on_cost, yield_on_value = totals.yields()
    total_profit = (
        sum_profit
        if totals.active_count > 0 and known_profit_count == totals.active_count
        else None
    )
    profit_rate = (
        total_profit / total_book if total_profit is not None and total_book else None
    )

    summary = Summary(
        total_book_value_jpy=total_book,
        total_market_value_jpy=totals.market,
        total_dividend_jpy=totals.dividend,
        total_benefit_jpy=totals.benefit,
        total_numerator_jpy=totals.numerator,
        yield_on_cost=yield_on_cost,
        yield_on_value=yield_on_value,
        total_profit_jpy=total_profit,
        profit_rate=profit_rate,
        missing_market_value_count=totals.active_count - totals.known_market,
    )
    return rows, summary


@dataclass
class MonthlyItem:
    """月別内訳の1行（ある月に、ある銘柄から入る配当・優待）。"""

    symbol: str
    name: str
    account: str
    dividend_jpy: float  # 年額 × その月の比率
    benefit_jpy: float  # 年額 ÷ 受取月の数（優待に比率の材料は無いので等分）
    total_jpy: float
    # 配当側のみを指す。推定した月なら True、表示基準の月（支払月 / 確定月）を
    # 銘柄で明示していれば False。優待は常に手動なので判定に含めない。
    estimated: bool
    # 優待内容（自由記述）。**その月に優待が入る行だけ**に載せる。配当だけの月へ
    # 書くと「優待 ¥0」の隣に商品券の説明が並び、その月に受け取れるように読める。
    benefit_detail: str = ""


@dataclass
class MonthBucket:
    month: int  # 1〜12
    dividend_jpy: float
    benefit_jpy: float
    items: list[MonthlyItem]  # 入力順。並び替えは表示層の責務
    # 配当（取崩モードでは取崩収入を含む）の資産クラス別内訳。月別グラフの色分け用。
    # 常に ASSET_CLASSES の全キーを持ち、Σ値 == dividend_jpy になる（分類は
    # asset_class の1関数だけ——表示側で通貨から判定し直すと USD 建て投信が米国株に化ける）。
    dividend_by_class: dict[str, float] = field(
        default_factory=lambda: {cls: 0.0 for cls in ASSET_CLASSES}
    )

    @property
    def total_jpy(self) -> float:
        return self.dividend_jpy + self.benefit_jpy


@dataclass
class MonthlyBreakdown:
    buckets: list[MonthBucket]  # 常に12件・1〜12月の昇順（空月も 0 で存在する）
    known_dividend_jpy: float
    known_benefit_jpy: float
    unknown_dividend_jpy: float  # 額はあるが（表示基準の）月が決まらなかった配当
    unknown_benefit_jpy: float  # 額はあるが受取月が未設定の優待
    unknown_symbols: list[str]  # 上記に該当した銘柄（重複なし・入力順）
    na_symbols: list[str]  # 配当額そのものが N/A の銘柄

    @property
    def known_total_jpy(self) -> float:
        return self.known_dividend_jpy + self.known_benefit_jpy

    @property
    def monthly_average_jpy(self) -> float:
        """按分できた年額の月平均。月不明ぶんは分子に含めない。"""
        return self.known_total_jpy / 12.0


def monthly_breakdown(
    rows: Iterable[dict], basis: str = DEFAULT_MONTHLY_BASIS
) -> MonthlyBreakdown:
    """compute_rows の row 列から、月ごとの配当・優待内訳を組む。

    basis（MONTHLY_BASES）は配当をどの月へ積むか: "payment"=支払月 / "record"=確定月。
    優待は受取月しか持たないので、どちらの基準でも受取月へ積む。

    月が決まらない額を黙って捨てると Σ(月別) と Summary の合計が食い違い、その差が
    画面のどこにも現れない。按分できなかった額は unknown_* へ積んで表示側が注記
    できるようにする。取崩モードで annual_dividend_jpy が取崩額に置き換わった
    ファンドは、支払月を手で指定していなければここに入る。

    annual_dividend_jpy が None（配当額そのものが不明）の行は 0 として積まず
    na_symbols へ回す。0 に潰すと「配当ゼロ」と「未取得」が区別できなくなる。
    """
    if basis not in MONTHLY_BASES:
        raise ValueError(f"未知の表示基準: {basis!r}")
    if basis == "record":
        ratios_key = "dividend_record_month_ratios"
        manual_key = "dividend_record_months_manual"
    else:
        ratios_key, manual_key = "dividend_month_ratios", "dividend_months_manual"
    buckets = [
        MonthBucket(month=m, dividend_jpy=0.0, benefit_jpy=0.0, items=[])
        for m in range(1, 13)
    ]
    by_month = {b.month: b for b in buckets}
    known_dividend = 0.0
    known_benefit = 0.0
    unknown_dividend = 0.0
    unknown_benefit = 0.0
    unknown_symbols: list[str] = []
    na_symbols: list[str] = []
    # 同一銘柄が配当と優待の両方で月不明になっても銘柄名は1度だけ数える。
    seen_unknown: set[str] = set()

    def _mark_unknown(symbol: str) -> None:
        if symbol not in seen_unknown:
            seen_unknown.add(symbol)
            unknown_symbols.append(symbol)

    for row in rows:
        # 呼び出し側は有効銘柄のみを渡す前提だが、集計対象外が紛れ込まないよう防御する。
        if row.get("active") is False:
            continue
        symbol = str(row.get("symbol") or "")
        name = str(row.get("name") or "")
        account = str(row.get("account") or "")
        estimated = not row.get(manual_key)
        benefit_detail = str(row.get("benefit_detail") or "")
        cls = asset_class(row.get("asset_type"), row.get("currency"))

        # 月ごとの取り分をここでまとめてから items へ落とす（同じ銘柄が配当と優待で
        # 同じ月に来たとき、行を2つに割らず1行にする）。
        per_month: dict[int, list[float]] = {}

        dividend_jpy = safe_float(row.get("annual_dividend_jpy"))
        if row.get("dividend_excluded"):
            # 選んでいない資産の優待銘柄。配当は数えない（N/A にも月不明にも
            # 積まない。比率だけで按分すると配当月に ¥0 の内訳行が出る）。
            pass
        elif dividend_jpy is None:
            na_symbols.append(symbol)
        else:
            ratios = row.get(ratios_key)
            if ratios:
                known_dividend += dividend_jpy
                for month, ratio in ratios.items():
                    per_month.setdefault(month, [0.0, 0.0])[0] += dividend_jpy * ratio
            elif dividend_jpy:
                unknown_dividend += dividend_jpy
                _mark_unknown(symbol)

        benefit_jpy = safe_float(row.get("annual_benefit_jpy")) or 0.0
        if benefit_jpy:
            months = row.get("benefit_months") or []
            if months:
                known_benefit += benefit_jpy
                share = benefit_jpy / len(months)
                for month in months:
                    per_month.setdefault(month, [0.0, 0.0])[1] += share
            else:
                unknown_benefit += benefit_jpy
                _mark_unknown(symbol)

        for month, (div_part, ben_part) in sorted(per_month.items()):
            bucket = by_month.get(month)
            if bucket is None:  # 範囲外の月はパーサが弾くはずだが念のため
                continue
            bucket.dividend_jpy += div_part
            bucket.dividend_by_class[cls] += div_part
            bucket.benefit_jpy += ben_part
            bucket.items.append(
                MonthlyItem(
                    symbol=symbol,
                    name=name,
                    account=account,
                    dividend_jpy=div_part,
                    benefit_jpy=ben_part,
                    total_jpy=div_part + ben_part,
                    estimated=estimated,
                    # 優待が無い月は空にする（説明と金額を必ず一致させる）。
                    benefit_detail=benefit_detail if ben_part else "",
                )
            )

    return MonthlyBreakdown(
        buckets=buckets,
        known_dividend_jpy=known_dividend,
        known_benefit_jpy=known_benefit,
        unknown_dividend_jpy=unknown_dividend,
        unknown_benefit_jpy=unknown_benefit,
        unknown_symbols=unknown_symbols,
        na_symbols=na_symbols,
    )


def latest_fx(rows: Iterable[FXRate]) -> FXRate | None:
    """為替履歴（fx.csv の行、追記順）から、使えるレートを持つ最後の行を返す。

    最終行をそのまま採ると、手編集で入った空欄・0・nan の行が現在のレートになる。
    FXRate.from_dict は空欄を 0.0 にし、_to_jpy は 0 を「レート無し」と扱うので、
    直前に有効なレートが残っていても USD 銘柄がすべて未算出になる（nan なら
    時価・配当が nan で汚れる）。正の有限値の行まで遡り、1つも無ければ None。
    取得日時（timestamp）も表示に使うので、値ではなく行を返す。
    """
    latest = None
    for row in rows:
        rate = safe_float(row.rate)
        if rate is not None and rate > 0:  # safe_float が nan/inf を None にする
            latest = row
    return latest
