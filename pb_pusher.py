import os
import subprocess
from datetime import datetime
from mcdreforged.api.all import *


# 1. 使用 MCDR 官方规范定义配置结构
class PluginConfig(Serializable):
    pb_files_dir: str = os.path.join(os.getcwd(), "pb_files")
    git_remote_url: str = ""


CONFIG_FILE = "pb_pusher.json"
config: PluginConfig

# 2. 使用 SimpleCommandBuilder 构建指令树
builder = SimpleCommandBuilder()


# 3. 核心指令：使用 git -C 参数直接控制指定文件夹，不碰全局工作目录
@builder.command("!!pbpush")
@new_thread("PBPusher_Worker")
def execute_git_push(src: CommandSource):
    # 权限检查：仅限管理员（Level 3+）使用
    if not src.has_permission(3):
        src.reply("§c[PBPusher] 权限不足！您必须是管理员才能执行同步。")
        return

    global config
    target_dir = config.pb_files_dir
    remote_url = config.git_remote_url

    # 检查 GitHub 远程地址是否为空
    if not remote_url or remote_url.strip() == "":
        src.reply("§c[PBPusher] 错误: GitHub 远程仓库地址为空！请先修改配置文件。")
        return

    # 检查本地 Git 目录是否存在
    if not os.path.exists(target_dir):
        src.reply(
            f"§c[PBPusher] 错误: 找不到本地 Git 文件夹 {target_dir}，请检查配置文件！"
        )
        return

    src.reply("§a[PBPusher] 正在将现有文件推送到 GitHub 远程仓库，请稍候...")

    try:
        # 1. 自动校准远程仓库地址（利用 git -C 指定目录）
        check_remote = subprocess.run(
            ["git", "-C", target_dir, "remote"], stdout=subprocess.PIPE, text=True
        )
        if "origin" not in check_remote.stdout:
            subprocess.run(
                ["git", "-C", target_dir, "remote", "add", "origin", remote_url]
            )
        else:
            subprocess.run(
                ["git", "-C", target_dir, "remote", "set-url", "origin", remote_url]
            )

        # 2. 构造标准的 Git 同步序列
        current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        commit_message = f"MCDR手动同步: {current_time}"

        commands = [
            ["git", "-C", target_dir, "add", "."],
            ["git", "-C", target_dir, "commit", "-m", commit_message],
            ["git", "-C", target_dir, "push", "origin", "main"],
        ]

        # 3. 顺序执行 Git 命令
        for cmd in commands:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            # 过滤掉“没有新内容需要 commit”的正常返回码
            if result.returncode != 0 and "commit" not in cmd[2]:
                src.reply(f"§c[PBPusher] Git 运行失败: {result.stderr.strip()}")
                return

        src.reply(f"§r🎉 §a[PBPusher] 推送成功！本地文件已同步至 GitHub 仓库。")

    except Exception as e:
        src.reply(f"§c[PBPusher] 推送过程中发生未知异常: {e}")


def on_load(server: PluginServerInterface, old):
    global config
    # 加载/生成配置文件
    config = server.load_config_simple(CONFIG_FILE, target_class=PluginConfig)

    # 注册命令树
    builder.register(server)
    server.logger.info("PBPusher (零路径依赖版) 加载成功！输入 !!pbpush 即可同步。")
