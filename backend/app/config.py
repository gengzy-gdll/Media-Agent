"""应用配置。

从环境变量与本地 .env 文件读取；API 密钥只放在本地环境变量中，
绝不出现在仓库、日志或模型输出里（见 docs/ETHICS.md 安全边界）。
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/
PROJECT_ROOT = BASE_DIR.parent

# 内容议题库目录（仓库根的 content/topics/）
CONTENT_DIR = PROJECT_ROOT / "content" / "topics"
# 前端静态文件目录
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def _load_dotenv(path: Path) -> None:
    """极简 .env 读取，避免额外依赖；不覆盖已存在的环境变量。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


_load_dotenv(BASE_DIR / ".env")

# 测试与预览可指向另一套议题目录（例如 tests/fixtures/topics）
if os.environ.get("CONTENT_DIR"):
    CONTENT_DIR = Path(os.environ["CONTENT_DIR"])


def _get(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


# ---- 模型 API（OpenAI 兼容接口：智谱 / DeepSeek / OpenAI / 本地服务均可）----
MODEL_API_KEY = _get("MODEL_API_KEY")
MODEL_BASE_URL = _get("MODEL_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
MODEL_NAME = _get("MODEL_NAME", "glm-4-flash")
LLM_TIMEOUT_SECONDS = float(_get("LLM_TIMEOUT_SECONDS", "20"))
LLM_MAX_RETRIES = int(_get("LLM_MAX_RETRIES", "1"))
LLM_CHALLENGE_JSON_MODE = _get("LLM_CHALLENGE_JSON_MODE", "1") == "1"
LLM_LOG_REJECTED_REPLY = _get("LLM_LOG_REJECTED_REPLY", "1") == "1"
_reply_log_dir = _get("LLM_CHALLENGE_REPLY_LOG_DIR")
LLM_CHALLENGE_REPLY_LOG_DIR = PROJECT_ROOT / _reply_log_dir if _reply_log_dir else None

# 未配置密钥或调用失败时，使用议题自带挑战脚本的降级模式
LLM_ENABLED = bool(MODEL_API_KEY)

# ---- 存储 ----
DATABASE_URL = _get("DATABASE_URL", f"sqlite:///{(BASE_DIR / 'media_agent.db').as_posix()}")

# ---- 管理端（议题人工审核）----
ADMIN_TOKEN = _get("ADMIN_TOKEN", "demo-admin-token")

# ---- 伦理约束常量（由程序强制执行，不依赖提示词）----
STAT_MIN_SAMPLE = int(_get("STAT_MIN_SAMPLE", "10"))  # 样本低于该值不展示百分比
MIN_CHALLENGE_ROUNDS = 1
MAX_CHALLENGE_ROUNDS = 5
DEFAULT_CHALLENGE_ROUNDS = 3
# 辩论时限（秒）：人机辩论上限 30 分钟；人人辩论默认 10 分钟，可在剩余 2 分钟内申请延长
AGENT_DEBATE_SECONDS = 30 * 60
HUMAN_DEBATE_SECONDS = 10 * 60
EXTEND_REMIND_SECONDS = 2 * 60
MAX_EXTEND_MINUTES = 30
MIN_CLARIFICATIONS = 1  # 先澄清理由，再挑战
MAX_INPUT_CHARS = 1000  # 用户单条输入上限
MAX_AGENT_CHARS_SESSION = 400  # 会话中 Agent 单条回复上限
MAX_AGENT_CHARS_DEBATE = 220  # 辩论中 Agent 单条回复上限
LOBBY_SUGGEST_AGENT_AFTER_SECONDS = 20  # 排队等待超过该秒数后建议切换人机对战

INTENSITIES = ("gentle", "balanced", "sharp")
INTENSITY_LABELS = {"gentle": "温和", "balanced": "平衡", "sharp": "犀利"}
