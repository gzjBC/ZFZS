# 追番助手应用镜像（FastAPI + 同源托管前端）
# 构建上下文为项目根目录（含 backend/ 与 frontend/）
# 不使用 # syntax 指令：内置 BuildKit 前端即可，避免初始化阶段直连 docker.io 拉取前端镜像

FROM python:3.12-slim AS base

# 包索引源（默认清华镜像，国内本地与云服务器构建都快；可通过 --build-arg PIP_INDEX_URL 覆盖）
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

# 从 PyPI 安装 uv，避免依赖 ghcr.io（国内访问 ghcr 不稳定）
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/usr/local \
    UV_INDEX_URL=${PIP_INDEX_URL}

WORKDIR /opt/app/backend

# 先只复制依赖清单，利用 Docker 层缓存
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev

# 复制后端与前端代码（main.py 以 backend.parent/frontend 定位前端）
COPY backend/ ./
COPY frontend/ /opt/app/frontend/

EXPOSE 8000

# 单 worker：SQLite + 内置维护任务，避免定时任务重复执行
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
