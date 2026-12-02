"""PromptRegistry quản lý tập trung các tệp System Prompt tái sử dụng cho Agent Template."""

from pathlib import Path

from app.core.config import PROJECT_ROOT
from app.core.exceptions import ConfigurationError


class PromptRegistry:
    """Nạp và quản lý các chỉ dẫn hệ thống từ thư mục `app/prompts/` hoặc chuỗi trực tiếp."""

    def __init__(self, prompts_dir: Path | None = None) -> None:
        self._prompts_dir = (prompts_dir or (PROJECT_ROOT / "app" / "prompts")).resolve()
        self._overrides: dict[str, str] = {}

    def register(self, key: str, content: str) -> None:
        """Đăng ký hoặc ghi đè nội dung prompt theo tên định danh."""
        self._overrides[key] = content.strip()

    def resolve(self, spec: str | None, *, default: str = "") -> str:
        """Giải mã cấu hình prompt: đọc từ tệp `.txt`/`.md` nếu tồn tại, ngược lại dùng chuỗi trực tiếp."""
        if not spec or not spec.strip():
            return default
        cleaned = spec.strip()
        if cleaned in self._overrides:
            return self._overrides[cleaned]

        is_file_ref = (
            "\n" not in cleaned
            and " " not in cleaned
            and cleaned.endswith((".txt", ".md"))
        )
        if is_file_ref:
            candidates = [
                PROJECT_ROOT / cleaned,
                self._prompts_dir / Path(cleaned).name,
                PROJECT_ROOT / "app" / cleaned,
            ]
            for path in candidates:
                if path.is_file():
                    return path.read_text(encoding="utf-8").strip()
            raise ConfigurationError(f"Không tìm thấy tệp System Prompt: '{cleaned}'.")

        return cleaned
