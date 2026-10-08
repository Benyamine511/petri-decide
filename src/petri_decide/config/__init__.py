"""Declarative configuration: loading and strict validation."""

from .loader import WorkflowConfig, load_config, read_config_file

__all__ = ["WorkflowConfig", "load_config", "read_config_file"]
