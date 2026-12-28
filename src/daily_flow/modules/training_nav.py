"""只从已确认的大世界、主菜单或漫游页前往历练。"""
from src.daily_flow.reconnect import monotonic, recoveries

from src.daily_flow.menu import TODO_LOCKED
from src.daily_flow.modules.pc_ui import read_pc
from src.daily_flow.modules.reward_types import HOME, MENU
from src.daily_flow.modules.training_entry import TrainingSkip, authorized
from src.daily_flow.modules.training_vision import Scene


def navigation_scene(frame, task, features, hit, bright_key=None):
    if hit('roam', 290, 191, 497, 281, .90):
        point = hit('training_nav_tab', 547, 200, 775, 276, .90)
        if (point and hit('foot', 215, 732, 352, 880, .90)
                and frame[225:255, 251:295, :3].mean() > 135
                and frame[225:255, 540:600, :3].mean() < 55):
            return Scene('roam', point)
        return Scene()
    if not (hit('menu_anchor',250,255,475,355,.84) or hit('hud_h',310,25,365,88,.84)
            or bright_key and bright_key()):
        return Scene()
    current = read_pc(frame, task, features, 'roam')
    if current.page == HOME:
        return Scene('world')
    if current.page == MENU and current.payload == (TODO_LOCKED,):
        return Scene('menu')
    if current.page == MENU and current.target('roam_entry'):
        return Scene('menu', current.target('roam_entry').point)
    return Scene()


def prepare(task, native, lease, journal, sample, guard):
    def check():
        guard()
        lease.assert_valid()
        journal.assert_clear()
        if not authorized(task):
            raise RuntimeError('从大世界或主菜单开始需先选择领取倍率并允许消耗精力领奖')

    def wait(allowed):
        deadline = monotonic()+8
        prior = None
        while monotonic() < deadline:
            guard()
            before = recoveries()
            view = sample()
            if before == recoveries() and view == prior and view.page in allowed:
                if view.page == 'menu' and view.point is None:
                    raise TrainingSkip(TODO_LOCKED)
                return view
            prior = view
            task.sleep(.1)
        reason = '未确认历练入口或下一页'
        if prior and prior.detail:
            reason += f'（{prior.detail}）'
            task.info_set('历练导航', reason)
        raise TrainingSkip(reason)

    view = wait({'world','menu','roam','prep','scroll','list','travel','gate_walk','open_prompt','difficulty','enter','battle'})
    from src.daily_flow import battle_mode
    if (view.page in ('world', 'menu') and not getattr(task, '_daily_simple_confirmed', False)
            and battle_mode.available()):
        check()
        battle_mode.ensure_simple(task, native, lease, journal)
        view = wait({'world','menu'})
    for page, destinations in [('world',{'menu'}),('menu',{'roam','prep','scroll','list'}),('roam',{'prep','scroll','list'})]:
        if view.page != page:
            continue
        check()
        if sample() != view:
            raise RuntimeError('页面已切换，未发送历练操作')
        if page == 'world':
            native.send_reward_esc(check)
        else:
            action = 'roam_entry' if page == 'menu' else 'training_tab'
            native.send_reward_point(action, view.point, check)
        task.info_set('历练导航', {'world':'打开主菜单','menu':'进入待办事项','roam':'切到历练'}[page])
        view = wait(destinations)
