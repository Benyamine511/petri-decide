"""Configuration déclarative : chargement et validation stricte."""

from .loader import WorkflowConfig, load_config, read_config_file

__all__ = ["WorkflowConfig", "load_config", "read_config_file"]
