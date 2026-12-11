"""服务层包：业务规则只写在这里，路由层只做参数解析与响应包装。

不做 eager import，避免 services 内部互相引用时形成循环导入。
按需 ``from app.services import auth`` 即可。
"""