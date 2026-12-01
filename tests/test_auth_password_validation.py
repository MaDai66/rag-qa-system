# -*- coding: utf-8 -*-
"""P1-1：改密接口参数校验，不访问数据库。

通过替换 UserService 验证：空密码/新旧相同在进入业务层之前就被拒绝，
正常输入才会调用 UserService.change_password。
"""
import asyncio
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from src.api.v1.auth import change_password
from src.core.security import CurrentUser
from src.schemas.auth_dto import ChangePasswordRequest

USER = CurrentUser(id="test-user", name="test", role="member")


def _call(old_password: str, new_password: str):
    async def run():
        with patch("src.api.v1.auth.UserService") as service_cls:
            service_cls.return_value.change_password = AsyncMock(return_value=True)
            try:
                result = await change_password(
                    ChangePasswordRequest(
                        old_password=old_password,
                        new_password=new_password,
                    ),
                    db=object(),
                    user=USER,
                )
                return result, service_cls
            except HTTPException as exc:
                return exc, service_cls

    return asyncio.run(run())


def test_empty_new_password_rejected():
    result, service_cls = _call("old-pass", "")
    assert isinstance(result, HTTPException)
    assert result.status_code == 400
    service_cls.assert_not_called()


def test_same_new_password_rejected():
    result, service_cls = _call("old-pass", "old-pass")
    assert isinstance(result, HTTPException)
    assert result.status_code == 400
    service_cls.assert_not_called()


def test_normal_change_delegates_to_service():
    result, service_cls = _call("old-pass", "new-pass")
    assert not isinstance(result, HTTPException)
    service_cls.return_value.change_password.assert_awaited_once()
