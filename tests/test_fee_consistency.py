# -*- coding: utf-8 -*-
"""费率配置双源一致性（F10 回归，2026-12-12）。

背景：最低佣金有两套来源——
  ① MARKET_CONFIG.fees（library/market_context.py）经 backtest_trader._apply_market_defaults
     注入 settings，是撮合扣费（TradeCenter._calculate_commission）的**唯一实际来源**；
  ② 各市场 adapter 的规则表（*_adapter 默认配置 / *_trading_rules_versions）。
两源曾漂移：hk/us 的 MARKET_CONFIG=5.0 而 adapter=0.0 → us 回测买 1 股 AAPL（~200 USD）
单边被收 5 USD 最低佣金（万 3 应 0.06，高估 ~80 倍；探针净盈亏 -5.72 USD 实证），
adapter 规则表的 0.0 从未进过扣费路径。

本文件锁两件事：
  1. MARKET_CONFIG 每个市场的 min_commission 与 adapter 规则表一致（防双源再漂移）；
  2. 扣费链路（_apply_market_defaults → _calculate_commission）对 us/hk 小额订单不再
     套 5 元最低佣金；cn 系（券商惯例 5 元）不受影响；CLI 显式传参仍最高优先。
"""
from argparse import Namespace

import pytest

from conftest import _make_context

ZERO_MIN_MARKETS = ('hk_stock', 'us_stock')


def _adapter_min_commissions(market):
    """adapter 规则表的各产品最低佣金 {product: min_commission}。"""
    from finhack.trader.backtest.markets import MARKET_ADAPTERS
    commission = MARKET_ADAPTERS[market]()._get_default_config()['trading_rules']['commission']
    return {product: rule['min_commission'] for product, rule in commission.items()}


def _configured_markets():
    """MARKET_CONFIG 与 adapter 映射的交集（已配置市场全集）。"""
    from finhack.library.market_context import MARKET_CONFIG
    from finhack.trader.backtest.markets import MARKET_ADAPTERS
    return sorted(set(MARKET_CONFIG) & set(MARKET_ADAPTERS))


@pytest.mark.parametrize('market', _configured_markets())
def test_min_commission_consistent_with_adapter_rules(market):
    """MARKET_CONFIG.fees.min_commission 与 adapter 规则表一致（全市场遍历）。"""
    from finhack.library.market_context import get_fees
    cfg_min = get_fees(market)['min_commission']
    rules = _adapter_min_commissions(market)
    assert rules, f'{market} adapter 规则表为空'
    if cfg_min > 0:
        # 市场默认有最低佣金：主产品（规则表首项）必须同值；
        # 个别产品豁免允许（如 cn_fund 货币 ETF 零佣金）。
        primary = next(iter(rules.values()))
        assert primary == cfg_min, f'{market} 双源漂移: MARKET_CONFIG={cfg_min} adapter={rules}'
    else:
        # 市场默认「无最低佣金」：adapter 任何产品都不得携带最低佣金
        assert set(rules.values()) == {0.0}, f'{market} 市场默认无最低佣金但 adapter={rules}'
    assert cfg_min in set(rules.values())


def _tc_after_market_defaults(market, cli=None):
    """走真实注入链：BacktestTrader._apply_market_defaults → TradeCenter。"""
    from finhack.trader.backtest.backtest_trader import BacktestTrader
    from finhack.trader.backtest.engine.trade_center import TradeCenter
    ctx = _make_context(market, '1d', 100000)
    dummy = Namespace(context=ctx, args=Namespace(_cmdline_args=dict(cli or {})))
    BacktestTrader._apply_market_defaults(dummy, market)
    return TradeCenter(ctx), ctx['settings']


@pytest.mark.parametrize('market,amount,symbol', [
    ('us_stock', 200.0, 'AAPL'),          # 1 股 ~200 USD：万 3 = 0.06 USD
    ('hk_stock', 16000.0, '00001.HK'),    # 100 股长和：万 3 = 4.8 HKD（< 旧最低 5）
])
def test_small_order_no_longer_hits_five_unit_minimum(market, amount, symbol):
    """F10 主断言：us/hk 小额订单佣金=费率×金额，不再被 5 元最低佣金兜底。"""
    from finhack.trader.backtest.models.enums import Side
    tc, settings = _tc_after_market_defaults(market)
    assert settings['min_commission'] == 0.0
    commission = tc._calculate_commission(amount, Side.BUY, symbol)
    assert commission == pytest.approx(amount * settings['open_commission'])
    assert commission < 5.0


def test_us_one_share_buy_commission_below_ten_cents():
    """审计实证场景：us 买 1 股 200 USD，佣金 < 0.1 USD（修前恒 5.0）。"""
    from finhack.trader.backtest.models.enums import Side
    tc, _ = _tc_after_market_defaults('us_stock')
    assert tc._calculate_commission(200.0, Side.BUY, 'AAPL') < 0.1


def test_cn_family_keeps_broker_minimum_commission():
    """cn 系不受 F10 影响：小额仍按 5 元最低佣金，大额按费率。"""
    from finhack.trader.backtest.models.enums import Side
    tc, settings = _tc_after_market_defaults('cn_future')
    assert settings['min_commission'] == 5.0
    assert tc._calculate_commission(1000.0, Side.BUY, 'ZN2611.SHF') == 5.0
    assert tc._calculate_commission(100000.0, Side.BUY, 'ZN2611.SHF') == pytest.approx(10.0)


def test_cli_min_commission_overrides_market_default():
    """券商实有最低佣金：CLI 显式传参仍最高优先（_apply_market_defaults 优先级链）。"""
    from finhack.trader.backtest.models.enums import Side
    tc, settings = _tc_after_market_defaults('us_stock', cli={'min_commission': 5.0})
    assert settings['min_commission'] == 5.0
    assert tc._calculate_commission(200.0, Side.BUY, 'AAPL') == 5.0


def test_cn_fund_does_not_pay_stock_stamp_duty():
    """ETF 不交印花税：cn_fund 的印花税取 0，不被 A 股 conf 税率套走。

    背景：conf 里的税率习惯是 A 股口径（卖出印花税 0.1%）。ETF 回测沿用这档税率，
    6 年回测被多收 3.6 万印花税（约 4 个百分点的收益）。CLI 显式传参仍最优先。
    """
    _, settings = _tc_after_market_defaults('cn_fund')
    assert settings['close_tax'] == 0.0
    assert settings['open_tax'] == 0.0


def test_cn_fund_keeps_conf_slippage_assumption():
    """滑点是**假设**不是事实：conf 设了就尊重，不被市场默认静默改掉。

    背景：项目 args.conf 里 slip=0.005（模板默认），cn_fund 市场默认是 0.001。
    9200 万成交额上这 0.4% 差出 44 个百分点的收益——属于项目自己的假设，
    要改请显式传 slip，不要框架替用户换。conf 的值经 args 进来（settings 初始化时读），
    _apply_market_defaults 不得用市场默认覆盖它。
    """
    from argparse import Namespace

    from conftest import _make_context
    from finhack.trader.backtest.backtest_trader import BacktestTrader
    ctx = _make_context('cn_fund', '1d', 100000)
    ctx['settings']['slip_value'] = 0.005          # settings 初始化时来自 conf
    dummy = Namespace(context=ctx, args=Namespace(_cmdline_args={}, slip=0.005))
    BacktestTrader._apply_market_defaults(dummy, 'cn_fund')
    assert ctx['settings']['slip_value'] == 0.005  # 没被市场默认的 0.001 覆盖


def test_cn_stock_keeps_conf_fee_habits():
    """A 股现货保留 conf 费率习惯（向后兼容）：卖出印花税 0.1%。"""
    _, settings = _tc_after_market_defaults('cn_stock')
    assert settings['close_tax'] == 0.001


def test_cli_close_tax_still_wins_for_cn_fund():
    """CLI 显式传参最高优先：cn_fund 想收印花税时也能收。"""
    _, settings = _tc_after_market_defaults('cn_fund', cli={'close_tax': 0.001})
    assert settings['close_tax'] == 0.001
