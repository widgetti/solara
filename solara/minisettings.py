import inspect
import os
from pathlib import Path
from typing import Any, Optional, List, Type

# similar API to pydantic/pydantic-settings but we prefer not to have a dependency on pydantic
# since we cannot be compatible with pydantic1 and 2
# NOTE: not a public api


def _get_type(annotation):
    check_optional_types = [str, int, float, bool, dict, list]
    for check_type in check_optional_types:
        if annotation == Optional[check_type]:
            return check_type
    if hasattr(annotation, "__origin__"):
        if annotation.__origin__ is dict:
            return dict
    return annotation


class _Field:
    def __init__(self, default=None, env=None, title=None, default_factory=None, gt=None, alias=None) -> None:
        self.default = default
        self.env = env
        self.fullenv = None
        self.title = title
        self.annotation = None
        self.default_factory = default_factory
        self.gt = gt
        self.alias = alias
        self.field_info = self
        self.extra = {"env_names": [env] if env else []}

    def __set_name__(self, owner, name):
        prefix = "SOLARA_"
        config = getattr(owner, "Config")
        if config:
            prefix = getattr(config, "env_prefix", prefix).upper()
            if hasattr(config, "fields"):
                fields = config.fields
                if name in fields:
                    self.alias = fields[name]
        self.name = name
        self.alias = self.alias or self.name
        self.title = self.title or self.name
        if self.env is None:
            self.env = f"{prefix}{self.name.upper()}"
        else:
            self.env = self.env
        self.annotation = owner.__annotations__.get(self.name)
        assert self.annotation is not None, f"Field {self.name} must have a type annotation"
        self.type_ = _get_type(self.annotation)

    def __get__(self, instance, owner):
        if instance is None:
            return self
        try:
            return instance.__dict__[self.name]
        except KeyError:
            raise AttributeError(self.name) from None


def convert(annotation, value: str) -> Any:
    check_sub_types: List[Type] = [str, int, float, bool, Path]
    for sub_type in check_sub_types:
        if annotation == Optional[sub_type]:
            annotation = sub_type
            return convert(annotation, value)
    for sub_type in check_sub_types:
        if annotation == List[sub_type]:  # type: ignore
            annotation = sub_type
            values = value.split(",")
            return [convert(sub_type, k) for k in values]
    if annotation is str:
        return value
    elif annotation is int:
        return int(value)
    elif annotation is float:
        return float(value)
    elif annotation is bool:
        if value in ("True", "true", "1"):
            return True
        elif value in ("False", "false", "0"):
            return False
        else:
            raise ValueError(f"Invalid boolean value {value}")
    else:
        # raise TypeError(f"Unsupported type {annotation}")
        return annotation(value)


def Field(*args, **kwargs) -> Any:
    return _Field(*args, **kwargs)


class BaseSettings:
    __fields__: dict
    _all_field_names: frozenset

    def __init__(self, **kwargs) -> None:
        cls = type(self)
        keys = {k.upper() for k in os.environ.keys()}
        field_keys = list(kwargs.keys())
        self.__dict__.update(kwargs)

        for key, field in list(cls.__dict__.items()):
            if key in kwargs or not isinstance(field, _Field):
                continue
            value = field.default
            if field.default_factory:
                value = field.default_factory()
            if field.env:
                env_key = field.env.upper()
                if env_key in keys:
                    for env_var_cased in os.environ.keys():
                        if env_key.upper() == env_var_cased.upper():
                            value = convert(field.annotation, os.environ[env_var_cased])
            self.__dict__[key] = value
            field_keys.append(key)
        self._keys = tuple(field_keys)

    def __init_subclass__(cls) -> None:
        cls.__fields__ = {}
        items = list(cls.__dict__.items())

        for key, value in items:
            if key.startswith("_") or key == "Config" or inspect.isfunction(value):
                continue
            if not isinstance(value, _Field):
                value = Field(value)
                setattr(cls, key, value)
                value.__set_name__(cls, key)
            cls.__fields__[key] = value
        inherited = set()
        for base in cls.__mro__:
            fields = getattr(base, "__fields__", None)
            if fields:
                inherited.update(fields)
        cls._all_field_names = frozenset(inherited)

    def dict(self, by_alias=True):
        values = {}
        inst_dict = self.__dict__
        all_fields = getattr(type(self), "_all_field_names", ())
        for key in self._keys:
            if key in inst_dict:
                value = inst_dict[key]
                if isinstance(value, BaseSettings):
                    value = value.dict(by_alias=by_alias)
                values[key] = value
        for key, value in inst_dict.items():
            if key not in values and key in all_fields:
                if isinstance(value, BaseSettings):
                    value = value.dict(by_alias=by_alias)
                values[key] = value
        return values
