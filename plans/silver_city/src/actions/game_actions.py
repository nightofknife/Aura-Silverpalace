"""Game lifecycle tasks run without a bridge session."""
from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services import game_lifecycle


@action_info(name="start_game", public=False, timeout=320,
             description="通过官方启动器启动白银之城，在登录页开始游戏并核对大世界状态。")
@requires_services(config="core/config")
def start_game(config):
    return game_lifecycle.start_game(resolve_runtime_config(config))


@action_info(name="close_game", public=False, timeout=75,
             description="退出白银之城和官方启动器，清理已核实的残留进程。")
@requires_services(config="core/config")
def close_game(config):
    return game_lifecycle.close_game(resolve_runtime_config(config))
