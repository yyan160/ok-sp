# WSL/Linux 离线测试镜像，由 run.sh 构建和调用。只跑离线合成测试，不能连接游戏、截图或输入。
FROM python:3.12-slim AS base
COPY requirements.txt /tmp/
# requirements.txt 的哈希只含 Windows wheel，这里只取版本约束；OpenCV、Qt 换成同版本的 Linux 包。
RUN grep -E '^[a-zA-Z]' /tmp/requirements.txt | awk '{print $1}' | sed 's/\[.*\]//' > /tmp/pins.txt \
 && grep -vE '^(pywin32|comtypes|mouse|pycaw|pydirectinput|pynput|pyappify|openvino-minimal|ok-.*)==' /tmp/pins.txt > /tmp/linux.txt \
 && grep -E '^(pynput|ok-script)==' /tmp/pins.txt > /tmp/no-deps.txt \
 && sed -n 's/^ok-opencv-minimal==/opencv-python-headless==/p' /tmp/pins.txt > /tmp/opencv.txt \
 && sed -nE 's/^ok-pyside-minimal==([0-9.]+[0-9]).*/PySide6==\1/p' /tmp/pins.txt > /tmp/qt.txt \
 && test -s /tmp/no-deps.txt && test -s /tmp/opencv.txt && test -s /tmp/qt.txt

FROM base AS plain
RUN python -m venv /venv && /venv/bin/pip install --no-cache-dir -c /tmp/linux.txt numpy -r /tmp/opencv.txt

FROM base AS full
RUN python -m venv /venv-ok \
 && /venv-ok/bin/pip install --no-cache-dir -r /tmp/linux.txt -r /tmp/opencv.txt -r /tmp/qt.txt
# pynput 依赖的 evdev 只有源码包，测试不需要；ok-script 的 Windows 依赖同样不装。
RUN /venv-ok/bin/pip install --no-cache-dir --no-deps -r /tmp/no-deps.txt

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git libgl1 libegl1 libglib2.0-0 \
    libxkbcommon0 libdbus-1-3 libfontconfig1 fonts-noto-cjk && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*'
COPY --from=plain /venv /venv
COPY --from=full /venv-ok /venv-ok
ENV PYTHONDONTWRITEBYTECODE=1 QT_QPA_PLATFORM=offscreen HOME=/tmp
