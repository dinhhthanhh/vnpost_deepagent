"""Reusable Agent Templates and Factory."""

from app.agents.agent_factory import (
    DEFAULT_TEMPLATES,
    AgentFactory,
    TemplateRegistry,
    build_default_dependencies,
)
from app.agents.base_agent import AgentDependencies, AgentRunResult, BaseAgent
from app.agents.chat_agent import BasicChatAgent
from app.agents.memory_agent import MemoryAgent
from app.agents.rag_agent import RAGAgent
from app.agents.research_agent import ResearchAgent, build_fs_permissions
from app.agents.tool_agent import ToolCallingAgent
from app.agents.workflow_agent import WorkflowAgent

__all__ = [
    "AgentDependencies",
    "AgentFactory",
    "AgentRunResult",
    "BaseAgent",
    "BasicChatAgent",
    "DEFAULT_TEMPLATES",
    "MemoryAgent",
    "RAGAgent",
    "ResearchAgent",
    "TemplateRegistry",
    "ToolCallingAgent",
    "WorkflowAgent",
    "build_default_dependencies",
    "build_fs_permissions",
]
