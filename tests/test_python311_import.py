"""0.4.1 ne s'importait pas sous Python 3.11 (``requires-python >= 3.11``).

``WorkflowConfig.detectors`` avait pour défaut ``MappingProxyType({})`` : sous 3.11,
``dataclasses`` refuse un défaut dont la classe n'est pas hachable (« mutable default
<class 'mappingproxy'> ... use default_factory ») ; 3.12 accepte la classe, mais l'objet
lui-même n'est pas hachable. Ce test échoue aussi sous 3.12 sur le code fautif.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import pkgutil

import petri_decide


def _dataclasses():
    for info in pkgutil.walk_packages(petri_decide.__path__, "petri_decide."):
        module = importlib.import_module(info.name)
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if obj.__module__ == module.__name__ and dataclasses.is_dataclass(obj):
                yield obj


def test_dataclass_defaults_are_hashable_as_python_3_11_requires():
    checked = 0
    for cls in _dataclasses():
        for item in dataclasses.fields(cls):
            if item.default is not dataclasses.MISSING:
                checked += 1
                hash(item.default)  # TypeError : défaut refusé par Python 3.11
    assert checked > 0


def test_workflow_config_detectors_default_is_an_empty_read_only_mapping():
    config = petri_decide.load_config(petri_decide.example_config())
    assert dict(config.detectors) == {}
    try:
        config.detectors["x"] = {}  # type: ignore[index]
    except TypeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("detectors doit rester en lecture seule")
