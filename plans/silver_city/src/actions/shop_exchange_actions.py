"""Aura entry point for 内幕交换."""
import json

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.shop_exchange import run_shop_exchange


def _pairs(entries):
    parsed = dict(entries)
    if len(parsed) != len(entries):
        raise ValueError("请勿重复填写同一物品 ID")
    return parsed


@action_info(name="shop_exchange", public=False, timeout=3600,
             description="预览或用指定预算内的古董币兑换目标物品。")
@requires_services(config="core/config")
def shop_exchange(config, targets="", preview=True, budget="", max_stamina=0, coin_source="auto"):
    if isinstance(targets, str):
        targets = json.loads(targets or "{}", object_pairs_hook=_pairs)
    if isinstance(budget, str):
        budget = json.loads(budget, object_pairs_hook=_pairs) if budget else None
    return run_shop_exchange(resolve_runtime_config(config), targets, preview=preview, budget=budget,
                             max_stamina=max_stamina, coin_source=coin_source)
