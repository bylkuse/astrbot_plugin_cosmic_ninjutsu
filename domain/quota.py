from dataclasses import dataclass, field


@dataclass
class QuotaContext:
    user_id: str
    group_id: str | None
    is_admin: bool
    user_balance: int
    group_balance: int

    user_blacklist: list[str]
    group_blacklist: list[str]
    user_whitelist: list[str]
    group_whitelist: list[str]
    enable_user_limit: bool
    enable_group_limit: bool


@dataclass
class QuotaTransaction:
    allowed: bool = False
    reject_reason: str = ""
    cost: int = 1
    real_cost: int = 0
    is_free: bool = False
    _committed_balances: tuple[int, int] | None = field(default=None, init=False, repr=False)

    def check_permission(self, ctx: QuotaContext, cost: int) -> bool:
        if type(cost) is not int or cost <= 0:
            raise ValueError("额度消耗必须为正整数。")
        self.cost = cost
        self.real_cost = 0
        self.allowed = False
        self.is_free = False
        self.reject_reason = ""
        self._committed_balances = None

        if ctx.is_admin:
            self.allowed = self.is_free = True
            return True

        if ctx.user_id in ctx.user_blacklist:
            self.reject_reason = "❌ 您已被加入黑名单。"
            return False
        if ctx.group_id and ctx.group_id in ctx.group_blacklist:
            self.reject_reason = "❌ 本群已被加入黑名单。"
            return False
        if ctx.user_whitelist and ctx.user_id not in ctx.user_whitelist:
            self.reject_reason = "❌ 您不在白名单中。"
            return False
        if ctx.group_id and ctx.group_whitelist and ctx.group_id not in ctx.group_whitelist:
            self.reject_reason = "❌ 本群不在白名单中。"
            return False

        self.is_free = not ctx.enable_user_limit and not ctx.enable_group_limit
        can_user_pay = ctx.enable_user_limit and ctx.user_balance >= cost
        can_group_pay = bool(ctx.group_id) and ctx.enable_group_limit and ctx.group_balance >= cost
        self.allowed = self.is_free or can_user_pay or can_group_pay
        if not self.allowed:
            self.reject_reason = f"❌ 次数不足 (需要 {cost} 次)。"
        return self.allowed

    def commit(self, ctx: QuotaContext) -> tuple[int, int]:
        if self._committed_balances is not None:
            return self._committed_balances
        if not self.allowed:
            return ctx.user_balance, ctx.group_balance

        user_balance = ctx.user_balance
        group_balance = ctx.group_balance
        if not self.is_free:
            if ctx.group_id and ctx.enable_group_limit and group_balance >= self.cost:
                group_balance -= self.cost
            elif ctx.enable_user_limit and user_balance >= self.cost:
                user_balance -= self.cost
            else:
                raise ValueError("额度发生变化，请重新检查支付能力。")
            self.real_cost = self.cost
        self._committed_balances = user_balance, group_balance
        return self._committed_balances
