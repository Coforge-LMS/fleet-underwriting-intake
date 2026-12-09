"""The prompts agents send to the LLM: one Markdown file each in ``config/prompts``."""

from fleetuw.config.settings import Settings


def load_prompt(settings: Settings, name: str) -> str:
    # The final newline is the file's, not the prompt's.
    path = settings.config_dir / "prompts" / f"{name}.md"
    return path.read_text(encoding="utf-8").removesuffix("\n")
