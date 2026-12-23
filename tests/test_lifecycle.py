"""启停:载入后端点、面板与发送失败的钩子都就位,停用后端口释放、后台任务结束。"""

from conftest import free_port, set_config


async def test_start_and_stop(env):
    from core.plugin import web_pages
    lifecycle, onebot, ui = env.m('lifecycle'), env.m('onebot.server'), env.m('webui.main')
    set_config(env, onebot_port=free_port())
    await lifecycle.start()
    try:
        assert onebot.status()['running'] and env.app.hook_manager.has('send_failed')
        assert web_pages.get_page_html(ui.PAGE_KEY)
        tasks = list(lifecycle._tasks)
    finally:
        await lifecycle.stop()
    assert not onebot.status()['running'] and not web_pages.get_page_html(ui.PAGE_KEY)
    assert tasks and all(t.cancelling() or t.done() for t in tasks)
