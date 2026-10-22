import asyncio
import io
import json
import re
import shlex
from dataclasses import replace

from astrbot.api import logger
from astrbot.api.platform import AstrMessageEvent, At
from astrbot.api.util import SessionController, session_waiter

from ..domain import (
    ApiRequest,
    ApiType,
    ConnectionPreset,
    GenerationConfig,
    PromptResolver,
    UserQuota,
)
from ..providers import ProviderManager
from ..services import ConfigService, KVHelper, StatsService
from ..utils import CommandParser
from ..views import ResponsePresenter
from .platform import PlatformAdapter


class ManagementHandler:
    def __init__(
        self,
        config_service: ConfigService,
        stats_service: StatsService,
        provider_manager: ProviderManager,
        prompt_resolver: PromptResolver,
        admin_ids: list[str],
    ):
        self.cfg = config_service
        self.stats = stats_service
        self.provider_mgr = provider_manager
        self.prompt_resolver = prompt_resolver
        self.admin_ids = admin_ids

    async def _check_admin(self, adapter: PlatformAdapter, is_admin: bool) -> bool:
        if not is_admin:
            await adapter.send_text(ResponsePresenter.unauthorized_admin())
            return False
        return True

    def _is_admin(self, event: AstrMessageEvent) -> bool:
        return event.get_sender_id() in self.admin_ids

    # 预设管理 (lmp/lmo)

    async def handle_preset_cmd(self, event: AstrMessageEvent, cmd_name: str, is_optimizer: bool):
        adapter = PlatformAdapter(event)

        # 1. 准备上下文
        if is_optimizer:
            data = self.cfg.optimizers
            item_name = "优化预设"
            update_func = self.cfg.update_optimizer
            del_func = self.cfg.delete_optimizer
            check_dup_func = self.cfg.find_optimizer_by_value
            ren_func = self.cfg.rename_optimizer
        else:
            data = self.cfg.prompts
            item_name = "生图预设"
            update_func = self.cfg.update_prompt
            del_func = self.cfg.delete_prompt
            check_dup_func = self.cfg.find_prompt_by_value
            ren_func = self.cfg.rename_prompt

        # 2. 解析
        prefixes = self.cfg.get_prefixes()
        parsed = CommandParser.parse(
            adapter.message_str.strip(),
            prefixes=prefixes,
            cmd_aliases={cmd_name, "lm预设", "lm优化", "lmp", "lmo"},
        )
        args = parsed.args

        # 3. 分发逻辑
        is_list_cmd = not args or args[0].lower() in ["l", "list"]
        if is_list_cmd:
            keys = sorted(data.keys())

            if not keys:
                await adapter.send_text(f"✨ {item_name}列表为空。")
                return

            is_simple = len(args) > 0 and args[0].lower() in ["l", "list"]
            cmd_p = self.cfg.get_display_prefix()

            full_text = ResponsePresenter.preset_list(
                data, item_name, p=cmd_p, cmd=cmd_name, simple_mode=is_simple
            )

            view_lines = full_text.split("\n")
            header = view_lines[0] if view_lines else f"✨ {item_name}列表"
            content = view_lines[1:] if view_lines else []

            await adapter.send_text_as_nodes(content, header=header)
            return

        sub_cmd = args[0]

        if sub_cmd.lower() == "del":
            if not await self._check_admin(adapter, self._is_admin(event)):
                return
            if len(args) < 2:
                await adapter.send_text(f"❌ 请指定要删除的{item_name}名称。")
                return
            name = args[1]
            success = await del_func(name)
            if success:
                await adapter.send_text(f"✅ 已删除 {item_name} [{name}]。")
            else:
                await adapter.send_text(f"❌ 删除失败: {item_name} [{name}] 不存在或受保护。")
            return

        if sub_cmd.lower() == "ren":
            if not await self._check_admin(adapter, self._is_admin(event)):
                return
            if len(args) < 3:
                await adapter.send_text("❌ 格式错误: ren <旧名> <新名>")
                return
            old, new = args[1], args[2]
            success = await ren_func(old, new)
            if success:
                await adapter.send_text(f"✅ 已重命名: [{old}] -> [{new}]")
            else:
                await adapter.send_text("❌ 重命名失败: 可能旧名不存在、新名已存在或为保留项。")
            return

        # 搜索
        full_arg_str = " ".join(args)
        if full_arg_str.startswith(":") and len(full_arg_str) > 1:
            keyword = full_arg_str[1:].strip()
            found = []
            for k, v in data.items():
                if keyword.lower() in k.lower() or keyword.lower() in v.lower():
                    found.append((k, v))

            full_search_text = ResponsePresenter.search_result(keyword, found)
            search_lines = full_search_text.split("\n")

            search_header = search_lines[0] if search_lines else "🔍 搜索结果"
            search_body = search_lines[1:] if search_lines else []

            if not found:
                await adapter.send_text(full_search_text)
            else:
                await adapter.send_text_as_nodes(search_body, header=search_header)
            return

        # 增改
        kv = KVHelper.parse(full_arg_str)
        if kv:
            key, val = kv
            if not await self._check_admin(adapter, self._is_admin(event)):
                return

            dup_key = check_dup_func(val)
            if dup_key and dup_key != key:
                await adapter.send_text(
                    ResponsePresenter.duplicate_item(item_name, dup_key) + " 无需重复添加。"
                )
                return

            if key in data:
                old_val = data[key]
                if old_val == val:
                    await adapter.send_text(f"💡 {item_name} [{key}] 内容未变更。")
                    return

                confirm_text = ResponsePresenter.overwrite_confirmation(
                    item_name, key, old_val, val
                )
                confirm_msg_id = await adapter.send_text(confirm_text)

                @session_waiter(timeout=30, record_history_chains=False)
                async def _waiter(controller: SessionController, ctx: AstrMessageEvent):
                    text = ctx.message_str.strip().lower()
                    if text in ["是", "y", "yes"]:
                        await update_func(key, val)
                        await ctx.send(ctx.plain_result(f"✅ 已更新 {item_name} [{key}]。"))
                        controller.stop()
                    elif text in ["否", "n", "no"]:
                        await ctx.send(ctx.plain_result("❌ 操作已取消。"))
                        controller.stop()

                try:
                    await _waiter(event)
                except TimeoutError:
                    await adapter.send_text("⌛ 操作超时，已取消。")
                except Exception as e:
                    logger.error(f"[Ninjutsu] 会话等待异常: {e}")
                    await adapter.send_text("❌ 发生未知错误，操作取消。")
                finally:
                    if confirm_msg_id:
                        await adapter.recall_message(confirm_msg_id)
            else:
                await update_func(key, val)
                await adapter.send_text(f"✅ 已添加 {item_name} [{key}]。")
            return

        # 详情
        key = args[0]
        content = data.get(key)
        if content:
            var_definitions = self.prompt_resolver.get_definitions()
            detail_text = ResponsePresenter.preset_detail(item_name, key, content, var_definitions)
            await adapter.send_text_as_nodes(detail_text.split("\n"))
        else:
            await adapter.send_text(f"❌ {item_name} [{key}] 不存在。")

    # 连接管理 (lmc)

    def _render_preset_feedback(self, success_msg: str, preset: ConnectionPreset) -> str:
        detail = ResponsePresenter.connection_detail(
            preset, p=self.cfg.get_display_prefix(), simple_mode=True
        )
        return f"{success_msg}\n\n{detail}"

    def _connection_help(self) -> str:
        p = self.cfg.get_display_prefix()
        kinds = " | ".join(kind.value for kind in ApiType)
        return (
            f"🔗 连接管理\n"
            f"{p}lmc [list] ▸ 查看连接\n"
            f"{p}lmc to <名称> ▸ 切换连接\n"
            f"{p}lmc add <名称> <协议> <地址> <模型> [on|off|auto] [Key1,Key2]\n"
            f"{p}lmc add <JSON对象> ▸ 导入连接（包含 name、api_type、api_url、model）\n"
            f"{p}lmc del <名称> / ren <旧名> <新名>\n"
            f"{p}lmc <名称> <model|api_type|api_url|stream> <值>\n"
            f'{p}lmc <名称> extra_body {{"quality":"high"}}\n'
            f"{p}lmc <名称> param <参数名> <JSON值> ▸ 设置单个请求参数\n"
            f"{p}lmc <名称> param <参数名> --del ▸ 删除请求参数\n"
            f"协议: {kinds}\n密钥管理: {p}lmk <名称> add/del ..."
        )

    @staticmethod
    def _connection_param_value(raw_text: str, prefixes: list[str]) -> str:
        """Read the final JSON value without losing quotes on scalar strings."""
        content = CommandParser.normalize_command_text(raw_text)
        for prefix in prefixes:
            if prefix and content.startswith(prefix):
                content = content[len(prefix) :].lstrip()
                break
        stream = io.StringIO(content)
        lexer = shlex.shlex(stream, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        for _ in range(4):  # command, preset name, "param", parameter name
            lexer.get_token()
        return content[stream.tell() :].strip()

    async def handle_connection_cmd(self, event: AstrMessageEvent):
        adapter = PlatformAdapter(event)
        prefixes = self.cfg.get_prefixes()
        cmd_p = self.cfg.get_display_prefix()
        aliases = {"lmc", "lm连接"}
        parsed = CommandParser.parse(
            adapter.message_str.strip(), prefixes=prefixes, cmd_aliases=aliases
        )
        args = parsed.args
        if not args or args[0].lower() in {"l", "list"}:
            msg = ResponsePresenter.connection_list_summary(
                self.cfg.connections, self.cfg.active_preset_name, p=cmd_p
            )
            await adapter.send_text_as_nodes(msg.split("\n"))
            return
        sub_cmd = args[0].lower()
        if sub_cmd in {"help", "h", "帮助"}:
            await adapter.send_text(self._connection_help())
            return
        is_admin = self._is_admin(event)
        # Switching is persistent, affects all users, and is an admin operation.
        if sub_cmd in {"to", "add", "del", "ren", "debug", "d"}:
            if not await self._check_admin(adapter, is_admin):
                return
            if sub_cmd == "to":
                if len(args) != 2:
                    await adapter.send_text(f"❌ 格式: {cmd_p}lmc to <名称>")
                    return
                target = args[1]
                if await self.cfg.set_active_connection(target):
                    await adapter.send_text(
                        self._render_preset_feedback(
                            f"✅ 已切换至连接预设 [{target}]。", self.cfg.get_active_preset()
                        )
                    )
                else:
                    await adapter.send_text(f"❌ 连接预设 [{target}] 不存在。")
                return
            if sub_cmd == "del":
                if len(args) != 2:
                    await adapter.send_text(f"❌ 格式: {cmd_p}lmc del <名称>")
                    return
                success = await self.cfg.delete_connection(args[1])
                await adapter.send_text(
                    f"✅ 已删除连接预设 [{args[1]}]。"
                    if success
                    else f"❌ 连接预设 [{args[1]}] 不存在。"
                )
                return
            if sub_cmd == "ren":
                if len(args) != 3:
                    await adapter.send_text(f"❌ 格式: {cmd_p}lmc ren <旧名> <新名>")
                    return
                if await self.cfg.rename_connection(args[1], args[2]):
                    await adapter.send_text(f"✅ 已重命名 [{args[1]}] -> [{args[2]}]。")
                else:
                    await adapter.send_text("❌ 重命名失败：旧名不存在、新名为空或已存在。")
                return
            if sub_cmd == "add":
                try:
                    if len(args) == 2 and args[1].lstrip().startswith("{"):
                        data = self.cfg.parse_json_object(args[1])
                    else:
                        if len(args) < 5:
                            await adapter.send_text(self._connection_help())
                            return
                        name, api_type, url, model = args[1:5]
                        stream = None
                        rest = args[5:]
                        if rest and rest[0].lower() in {
                            "true",
                            "false",
                            "on",
                            "off",
                            "1",
                            "0",
                            "auto",
                            "none",
                            "null",
                        }:
                            stream = self.cfg.parse_stream(rest.pop(0))
                        data = {
                            "name": name,
                            "api_type": api_type.lower(),
                            "api_url": url,
                            "model": model,
                            "stream": stream,
                            "api_keys": [k for k in re.split(r"[,，\s]+", " ".join(rest)) if k],
                        }
                    preset = self.cfg.connection_from_dict(data)
                    if preset.name in self.cfg.connections:
                        await adapter.send_text(
                            "❌ 该连接名称已存在，请使用属性修改指令或选择其他名称。"
                        )
                        return
                    await self.cfg.update_connection(preset)
                except (ValueError, TypeError):
                    await adapter.send_text(
                        "❌ 连接配置无效，请检查协议、HTTP(S) 地址、密钥列表及 JSON 对象格式。"
                    )
                    return
                await adapter.send_text(
                    self._render_preset_feedback(f"✅ 已成功添加连接预设 [{preset.name}]。", preset)
                )
                return
            basic_conf = self.cfg._astr_config.setdefault("Basic_Config", {})
            new_state = not basic_conf.get("debug_prompt", False)
            basic_conf["debug_prompt"] = new_state
            await self.cfg.save_all()
            await adapter.send_text(
                f"{'✅' if new_state else '❌'} 调试模式已{'开启' if new_state else '关闭'}。"
            )
            return

        target_name = args[0]
        preset = self.cfg.connections.get(target_name)
        if preset is None:
            await adapter.send_text(f"❌ 连接预设 [{target_name}] 不存在。")
            return
        if len(args) > 1:
            if not await self._check_admin(adapter, is_admin):
                return
            prop = {"api_base": "api_url", "type": "api_type", "params": "extra_body"}.get(
                args[1].lower(), args[1].lower()
            )
            allowed = {
                "model",
                "api_type",
                "api_url",
                "stream",
                "extra_body",
                "extra_headers",
                "param",
            }
            if prop not in allowed or len(args) < 3:
                await adapter.send_text(self._connection_help())
                return
            data = self.cfg.connection_to_dict(preset)
            try:
                if prop == "param":
                    if len(args) < 4 and not parsed.params.get("del"):
                        await adapter.send_text(
                            f"❌ 格式: {cmd_p}lmc <名称> param <参数名> <JSON值|--del>"
                        )
                        return
                    extra = self.cfg.parse_json_object(data.get("extra_body"))
                    if parsed.params.get("del") or (len(args) >= 4 and args[3] == "--del"):
                        extra.pop(args[2], None)
                    else:
                        raw_value = self._connection_param_value(parsed.raw_text, prefixes)
                        try:
                            extra[args[2]] = json.loads(raw_value)
                        except ValueError:
                            # Retain shell-quoted JSON and plain string compatibility.
                            unquoted = " ".join(args[3:])
                            try:
                                extra[args[2]] = json.loads(unquoted)
                            except ValueError:
                                extra[args[2]] = unquoted
                    data["extra_body"] = extra
                elif prop in {"extra_body", "extra_headers"}:
                    data[prop] = self.cfg.parse_json_object(" ".join(args[2:]))
                else:
                    if len(args) != 3:
                        await adapter.send_text("❌ 属性值含空格时，请使用引号包裹。")
                        return
                    data[prop] = args[2].lower() if prop == "api_type" else args[2]
                updated = self.cfg.connection_from_dict(data)
                await self.cfg.update_connection(updated)
            except (ValueError, TypeError):
                await adapter.send_text(
                    "❌ 参数无效。请检查协议、HTTP(S) 地址、stream 策略或 JSON 对象格式。"
                )
                return
            await adapter.send_text(
                self._render_preset_feedback(f"✅ 已更新 [{target_name}] 的 {prop} 属性。", updated)
            )
            return

        waiting_msg_id = await adapter.send_text("🔍 正在连接服务器获取可用模型列表，请稍候...")
        conn_conf = self.cfg._astr_config.get("Connection_Config", {})
        request = ApiRequest(
            api_key="",
            preset=preset,
            gen_config=GenerationConfig(prompt=""),
            proxy_url=conn_conf.get("proxy_url") if conn_conf.get("use_proxy") else None,
        )
        try:
            models = await self.provider_mgr.get_models(request)
        except Exception as exc:
            logger.warning(f"[Management] 获取模型列表失败: {type(exc).__name__}")
            models = []
        finally:
            if waiting_msg_id:
                await adapter.recall_message(waiting_msg_id)
        msg = ResponsePresenter.connection_detail(preset, p=cmd_p, available_models=models)
        await adapter.send_text_as_nodes(msg.split("\n"))

    # 密钥管理 (lmk)

    async def handle_key_cmd(self, event: AstrMessageEvent):
        adapter = PlatformAdapter(event)
        if not await self._check_admin(adapter, self._is_admin(event)):
            return
        cmd_p = self.cfg.get_display_prefix()
        parsed = CommandParser.parse(
            adapter.message_str.strip(),
            prefixes=self.cfg.get_prefixes(),
            cmd_aliases={"lmk", "lm密钥"},
        )
        args = list(parsed.args)
        target_name = self.cfg.active_preset_name
        explicit_target = False
        # Support both /lmk <name> del 1 and the historically documented
        # /lmk del <name> 1, alongside /lmk del 1 for the active preset.
        if args and args[0] in self.cfg.connections:
            target_name, args = args[0], args[1:]
            explicit_target = True
        elif (
            len(args) >= 2
            and args[0].lower() in {"add", "del", "list", "l"}
            and args[1] in self.cfg.connections
        ):
            target_name = args.pop(1)
            explicit_target = True
        elif (
            len(args) >= 2
            and args[0].lower() not in {"add", "del", "list", "l", "help", "h", "帮助"}
            and args[1].lower() in {"add", "del", "list", "l"}
        ):
            await adapter.send_text(f"❌ 连接预设 [{args[0]}] 不存在。")
            return
        elif args and (
            (args[0].lower() in {"list", "l"} and len(args) >= 2)
            or (args[0].lower() == "del" and len(args) >= 3)
        ):
            await adapter.send_text(f"❌ 连接预设 [{args[1]}] 不存在。")
            return
        preset = self.cfg.connections.get(target_name)
        if preset is None:
            await adapter.send_text("❌ 当前无有效连接预设。")
            return

        def current_view(status_map=None) -> str:
            return ResponsePresenter.key_list(
                target_name,
                self.cfg.connections[target_name].api_keys,
                p=cmd_p,
                status_map=status_map,
            )

        if not args or args[0].lower() in {"l", "list"}:
            status_map = {
                key: status
                for key in preset.api_keys
                if (status := self.provider_mgr.get_cached_key_status(key, preset))
            }
            conn_conf = self.cfg._astr_config.get("Connection_Config", {})
            proxy_url = conn_conf.get("proxy_url") if conn_conf.get("use_proxy") else None
            if explicit_target and preset.api_keys:
                waiting_msg_id = await adapter.send_text(
                    f"🔍 正在检测 [{target_name}] 的 {len(preset.api_keys)} 个密钥可用性，请稍候..."
                )
                semaphore = asyncio.Semaphore(5)

                async def check_key(key):
                    async with semaphore:
                        try:
                            status_map[key] = await self.provider_mgr.test_key_availability(
                                preset, key, proxy_url=proxy_url
                            )
                        except Exception:
                            status_map[key] = "⚠️ 检测失败"

                try:
                    await asyncio.gather(*(check_key(key) for key in preset.api_keys))
                finally:
                    if waiting_msg_id:
                        await adapter.recall_message(waiting_msg_id)
            await adapter.send_text_as_nodes(current_view(status_map).split("\n"))
            return

        sub = args[0].lower()
        if sub == "del":
            if len(args) != 2:
                await adapter.send_text(f"❌ 格式: {cmd_p}lmk [名称] del <序号|all>")
                return
            if args[1].lower() == "all":
                await self.cfg.update_connection(replace(preset, api_keys=[]))
                await adapter.send_text(f"🗑️ 已清空 [{target_name}] 的所有 Key。")
                return
            try:
                index = int(args[1])
            except ValueError:
                await adapter.send_text("❌ 序号必须是正整数。")
                return
            success, _ = await self.cfg.delete_api_key(target_name, index)
            if success:
                await adapter.send_text_as_nodes(
                    (f"🗑️ 已删除 [{target_name}] 的第 {index} 个 Key。\n\n" + current_view()).split(
                        "\n"
                    )
                )
            else:
                await adapter.send_text("❌ 删除失败：序号无效。")
            return
        if sub in {"help", "h", "帮助"}:
            await adapter.send_text(
                f"🔑 {cmd_p}lmk [名称] list\n"
                f"{cmd_p}lmk [名称] add <Key1,Key2...>\n"
                f"{cmd_p}lmk [名称] del <序号|all>"
            )
            return
        if sub == "add":
            args = args[1:]
        keys = [key for key in re.split(r"[,，\s]+", " ".join(args)) if key]
        added, duplicates = await self.cfg.add_api_keys(target_name, keys)
        if added:
            message = f"✅ 已向 [{target_name}] 添加 {added} 个 Key。"
            if duplicates:
                message += f" (忽略 {duplicates} 个重复)"
            await adapter.send_text_as_nodes((message + "\n\n" + current_view()).split("\n"))
        elif duplicates:
            await adapter.send_text(f"💡 {duplicates} 个 Key 已存在，无需重复添加。")
        else:
            await adapter.send_text("❌ 未提供有效的 Key。")

    # 数据&看板 (lm)

    async def handle_stats_cmd(self, event: AstrMessageEvent):
        adapter = PlatformAdapter(event)
        is_admin = self._is_admin(event)

        target_user_id = None
        target_group_id = adapter.group_id
        number_arg = None

        for seg in event.message_obj.message:
            if isinstance(seg, At):
                target_user_id = str(seg.qq)
                break

        parsed = CommandParser.parse(
            adapter.message_str.strip(),
            prefixes=self.cfg.get_prefixes(),
            cmd_aliases={"lm", "lm次数"},
        )

        for arg in parsed.args:
            if arg.lstrip("-").isdigit():
                val = int(arg)
                if number_arg is None:
                    number_arg = val
            elif not target_user_id and arg.isdigit() and len(arg) > 5:
                target_user_id = arg

        if is_admin and number_arg is not None:
            delta = number_arg
            if target_user_id:
                t_id = target_user_id
                is_group_target = False
                target_name = f"用户 {t_id}"
            elif target_group_id:
                t_id = target_group_id
                is_group_target = True
                target_name = f"群 {t_id}"
            else:
                t_id = adapter.sender_id
                is_group_target = False
                target_name = "自己"

            if delta == 0:
                new_val = await self.stats.admin_set_balance(t_id, 0, is_group=is_group_target)
                action_str = "清空/重置"
            else:
                new_val = await self.stats.admin_modify_balance(
                    t_id, delta, is_group=is_group_target
                )
                action_str = "增加" if delta > 0 else "扣除"

            await adapter.send_text(
                f"✅ 已{action_str} {target_name} 的额度。\n当前余额: {new_val}"
            )
            return

        if is_admin and target_user_id:
            ctx = await self.stats.get_quota_context(target_user_id, None, False)
            uq = UserQuota(target_user_id, ctx.user_balance)
            msg = f"👤 用户 {target_user_id} 数据:\n"
            msg += f"💳 剩余额度: {uq.remaining} 次"
            await adapter.send_text(msg)
            return

        user_id = adapter.sender_id
        checkin_res = await self.stats.perform_checkin(user_id)
        dash_data = self.stats.get_dashboard_data()

        ctx = await self.stats.get_quota_context(user_id, adapter.group_id, is_admin)
        uq = UserQuota(user_id, ctx.user_balance)

        msg = ResponsePresenter.stats_dashboard(uq, ctx.group_balance, checkin_res, dash_data)
        msg_id = await adapter.send_text(msg)
        recall_conf = self.cfg._astr_config.get("Recall_Config", {})
        if recall_conf.get("enable_result_recall", False):
            delay = int(recall_conf.get("result_recall_time", 90))
            adapter.schedule_recall(msg_id, delay)
        return

    # 帮助 (lmh)

    async def handle_help_cmd(self, event: AstrMessageEvent):
        adapter = PlatformAdapter(event)
        cmd_p = self.cfg.get_display_prefix()

        parsed = CommandParser.parse(
            adapter.message_str.strip(),
            prefixes=self.cfg.get_prefixes(),
            cmd_aliases={"lmh", "lm帮助"},
        )
        args = parsed.args

        sub = args[0].lower() if args else ""
        content = ""

        if sub in ["参数", "param", "p"]:
            content = ResponsePresenter.help_params()
        elif sub in ["变量", "var", "v"]:
            var_definitions = self.prompt_resolver.get_definitions()
            content = ResponsePresenter.help_vars(var_definitions)
        else:
            prefix = self.cfg._astr_config.get("Basic_Config", {}).get("extra_prefix", "lmi")
            content = ResponsePresenter.main_menu(prefix, p=cmd_p)
        await adapter.send_text_as_nodes(content.split("\n"))
