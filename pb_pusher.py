import os
import subprocess
import time
from datetime import datetime
from threading import Thread
from mcdreforged.api.all import *


# 1. 定义配置结构
class PluginConfig(Serializable):
    pb_files_dir: str = os.path.join(os.getcwd(), "pb_files")
    git_remote_url: str = ""
    auto_push_times: list[str] = ["04:00", "16:00"]


CONFIG_FILE = "pb_pusher.json"
config: PluginConfig
server_instance: PluginServerInterface = None

# 2. 使用 SimpleCommandBuilder 构建指令树
builder = SimpleCommandBuilder()


# 辅助函数：将字节大小转换为更易读的格式
def format_size(bytes_size):
    for unit in ["B", "KB", "MB", "GB"]:
        if bytes_size < 1024.0:
            return f"{bytes_size:.2f} {unit}"
        bytes_size /= 1024.0
    return f"{bytes_size:.2f} TB"


# 核心业务：纯粹的 Git 推送逻辑
def pure_git_push_logic(src: CommandSource):
    global config
    target_dir = config.pb_files_dir
    remote_url = config.git_remote_url

    if not remote_url or remote_url.strip() == "":
        src.reply("§c[PBPusher] 错误: GitHub 远程仓库地址为空！请先修改配置文件。")
        return False

    if not os.path.exists(target_dir):
        src.reply(
            f"§c[PBPusher] 错误: 找不到本地 Git 文件夹 {target_dir}，请检查配置文件！"
        )
        return False

    try:
        # 1. 先抓取本地实际发生的有效变化
        status_result = subprocess.run(
            ["git", "-C", target_dir, "status", "--porcelain"],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        lines = [
            line.strip() for line in status_result.stdout.split("\n") if line.strip()
        ]
        valid_lines = [line for line in lines if not line.startswith("D")]

        total_changed_size = 0
        file_details = []

        for line in valid_lines:
            parts = line.split(maxsplit=1)
            if len(parts) < 2:
                continue
            status_code, file_path = parts[0], parts[1]
            file_path = file_path.strip('"')
            full_path = os.path.join(target_dir, file_path)

            file_size = 0
            if os.path.exists(full_path) and os.path.isfile(full_path):
                file_size = os.path.getsize(full_path)
                total_changed_size += file_size

            status_text = "§6[修改]" if "M" in status_code else "§a[新增]"
            file_details.append(
                f" {status_text} §f{file_path} §7({format_size(file_size)})"
            )

        src.reply("§a[PBPusher] 正在将现有文件推送到 GitHub 远程仓库，请稍候...")
        if file_details:
            src.reply(
                f"§b[PBPusher] 📝 监测到本地新增/修改变动（共 {len(file_details)} 个，累计大小: {format_size(total_changed_size)}）："
            )
            for detail in file_details[:8]:
                src.reply(detail)
            if len(file_details) > 8:
                src.reply(f" §7... 以及其他 {len(file_details) - 8} 个文件变动")
        else:
            src.reply("§7[PBPusher] 本地未见新增，将强制向远程仓库发起同步校验...")

        # 2. 自动校准远程仓库地址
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

        # 3. 构造标准的 Git 同步命令序列
        current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        commit_message = (
            f"MCDR自动同步: {current_time}"
            if isinstance(src, ConsoleCommandSource)
            else f"MCDR手动同步: {current_time}"
        )

        commands = [
            ["git", "-C", target_dir, "add", "--ignore-removal", "."],
            ["git", "-C", target_dir, "commit", "--allow-empty", "-m", commit_message],
            ["git", "-C", target_dir, "push", "origin", "main"],
        ]

        # 4. 顺序执行 Git 命令
        for cmd in commands:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

            if result.returncode != 0:
                output_combined = (result.stdout + "\n" + result.stderr).lower()
                if "everything up-to-date" in output_combined:
                    continue

                error_msg = (
                    result.stderr.strip()
                    if result.stderr.strip()
                    else result.stdout.strip()
                )
                src.reply(f"§c[PBPusher] Git 运行失败: {error_msg}")
                return False

        src.reply(f"§r🎉 §a[PBPusher] 推送成功！本地文件已同步至 GitHub 仓库。")
        return True

    except Exception as e:
        src.reply(f"§c[PBPusher] 推送过程中发生未知异常: {e}")
        return False


# 3. 手动指令 !!pbpush 绑定
@builder.command("!!pbpush")
@new_thread("PBPusher_Manual_Worker")
def execute_git_push(src: CommandSource):
    if not src.has_permission(3):
        src.reply("§c[PBPusher] 权限不足！您必须是管理员才能执行同步。")
        return
    pure_git_push_logic(src)


# 4. 核心优化：跨插件事件处理器
@new_thread("PBPusher_Event_Worker")
def on_server_event(server: PluginServerInterface, event: PluginEvent, args: dict):
    # 允许匹配带有命名空间前缀或裸ID的各种奇葩格式 (包含 created 或 deleted 即可)
    if "prime_backup" in event.id and ("created" in event.id or "deleted" in event.id):
        action_type = "创建" if "created" in event.id else "删除"

        # 🌟 强力日志：只要进来这一步，控制台必打印，用来Debug
        server.logger.info(
            f"§b[PBPusher] 成功捕获到 PrimeBackup 备份{action_type}事件 (ID: {event.id})，正在拉起上传线程..."
        )

        console_source = server.get_plugin_command_source()
        pure_git_push_logic(console_source)


# 5. 后台定时检测守护线程
def timer_worker():
    global config, server_instance
    last_triggered_minute = ""
    time.sleep(5)

    while True:
        try:
            now = datetime.now()
            current_hm = now.strftime("%H:%M")

            if (
                current_hm in config.auto_push_times
                and current_hm != last_triggered_minute
            ):
                last_triggered_minute = current_hm
                server_instance.logger.info(
                    f"[PBPusher] 触发定时自动同步任务 ({current_hm})"
                )

                console_source = server_instance.get_plugin_command_source()
                pure_git_push_logic(console_source)

            time.sleep(30)
        except Exception as e:
            if server_instance:
                server_instance.logger.error(f"[PBPusher] 定时器线程发生异常: {e}")
            time.sleep(10)


# 🌟 核心优化：延迟事件注册函数，防止在 MCDR 还没初始化完时死锁
def delay_register_listeners(server: PluginServerInterface):
    time.sleep(1.0)  # 稳稳地睡一秒，等全盘插件加载就位
    try:
        server.register_event_listener("prime_backup.created", on_server_event)
        server.register_event_listener("prime_backup.deleted", on_server_event)
        server.logger.info(f"[PBPusher] 跨插件动态事件监听器已成功挂载。")
    except Exception as e:
        server.logger.error(f"[PBPusher] 挂载事件监听器失败: {e}")


def on_load(server: PluginServerInterface, old):
    global config, server_instance
    server_instance = server

    config = server.load_config_simple(CONFIG_FILE, target_class=PluginConfig)

    builder.register(server)

    # 异步去执行延迟挂载，绝不卡主线程
    Thread(target=delay_register_listeners, args=(server,), daemon=True).start()

    t = Thread(target=timer_worker, name="PBPusher_Timer_Thread", daemon=True)
    t.start()

    server.logger.info(f"PBPusher加载成功！")
