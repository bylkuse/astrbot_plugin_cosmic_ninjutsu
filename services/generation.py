import time

from astrbot.api import logger

from ..domain import (
    APIErrorType,
    ApiRequest,
    GenerationConfig,
    GenResult,
    PluginError,
    QuotaTransaction,
)
from ..providers import ProviderManager
from ..utils import Err, Ok, Result
from .config import ConfigService
from .stats import StatsService


class GenerationService:
    def __init__(
        self,
        provider_manager: ProviderManager,
        config_service: ConfigService,
        stats_service: StatsService,
    ):
        self.provider_mgr = provider_manager
        self.config_service = config_service
        self.stats_service = stats_service

    async def generate_image(
        self,
        ctx_map: dict,
        gen_config: GenerationConfig,
        image_bytes: list[bytes],
        proxy_url: str | None = None,
    ) -> Result[GenResult, PluginError]:
        conn_preset = self.config_service.get_active_preset()
        if not conn_preset:
            return Err(
                PluginError(
                    APIErrorType.INVALID_ARGUMENT, "未配置有效的连接预设，请联系管理员配置。"
                )
            )

        user_id = str(ctx_map.get("user_id", "0"))
        group_id = ctx_map.get("group_id")
        is_admin = ctx_map.get("is_admin", False)
        request = ApiRequest(
            api_key="",
            preset=conn_preset,
            gen_config=gen_config,
            image_bytes_list=image_bytes,
            proxy_url=proxy_url,
            debug_mode=self.config_service.is_debug_mode(),
        )
        try:
            cost = await self.provider_mgr.get_request_cost(request)
        except PluginError as error:
            return Err(error)
        except (ValueError, TypeError) as error:
            return Err(PluginError(APIErrorType.INVALID_ARGUMENT, str(error)))

        # Serialize requests sharing a payer, so concurrent jobs cannot spend
        # the same user or shared group balance twice.
        async with self.stats_service.quota_scope(user_id, group_id):
            quota_ctx = await self.stats_service.get_quota_context(user_id, group_id, is_admin)
            transaction = QuotaTransaction()
            if not transaction.check_permission(quota_ctx, cost):
                return Err(PluginError(APIErrorType.QUOTA_EXHAUSTED, transaction.reject_reason))

            if not request.debug_mode and not await self.stats_service.check_rate_limit(group_id):
                return Err(PluginError(APIErrorType.RATE_LIMIT, "本会话请求过于频繁，请稍后再试。"))

            started = time.monotonic()
            result = await self.provider_mgr.generate(request)
            if result.is_err():
                return result

            gen_result = result.unwrap()
            if not gen_result.images:
                return Err(
                    PluginError(APIErrorType.TRANSIENT_ERROR, "上游未返回图片，未扣除次数。")
                )
            gen_result.cost_time = time.monotonic() - started
            gen_result.connection_preset = conn_preset
            user_balance, group_balance = transaction.commit(quota_ctx)
            gen_result.actual_cost = transaction.real_cost
            try:
                await self.stats_service.record_success(
                    user_id, group_id, user_balance, group_balance
                )
            except Exception:
                logger.exception("[GenerationService] 图片已生成，统计 KV 写入失败，等待后台重试。")
                gen_result.storage_warning = True
            return Ok(gen_result)
