# 从受信任的基础镜像构建。不要 COPY 工作区、凭据或候选的安装脚本。
FROM python:3.12-slim
RUN pip install --no-cache-dir 'pytest>=8,<9' 'fastapi>=0.115,<1' 'httpx>=0.27,<1' 'uvicorn>=0.30,<1' 'pydantic>=2.7,<3'
USER 65534:65534
