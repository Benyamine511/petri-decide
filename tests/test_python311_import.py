"""0.4.1 did not import on Python 3.11 (``requires-python >= 3.11``).

``WorkflowConfig.detectors`` defaulted to ``MappingProxyType({})``: on 3.11,
``dataclasses`` refuses a default whose class is not hashable ("mutable default
<class 'mappingproxy'> ... use default_factory"); 3.12 accepts the class, but the object
itself is not hashable. This test also fails on 3.12 with the faulty code.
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
                hash(item.default)  # TypeError: default refused by Python 3.11
    assert checked > 0


def test_workflow_config_detectors_default_is_an_empty_read_only_mapping():
    config = petri_decide.load_config(petri_decide.example_config())
    assert dict(config.detectors) == {}
    try:
        config.detectors["x"] = {}  # type: ignore[index]
    except TypeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("detectors must stay read-only")
