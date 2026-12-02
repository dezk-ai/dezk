"""Borrowed complete-input ledger contract.

This application guard supplies evidence, not authorization or a new boundary.
The view keeps its owner alive and never closes the borrowed ledger.
"""
from sys import modules
from types import ModuleType, TracebackType
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from .model_broker import ModelLedger


class ModelInputLedgerView(Protocol):
    def __enter__(self) -> 'ModelLedger': ...

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 traceback: TracebackType | None) -> Literal[False]: ...


class _BorrowedModelInputLedger:
    def __init__(self, owner, ledger):
        self._owner, self._ledger = owner, ledger

    def __enter__(self):
        return self._ledger

    def __exit__(self, kind, error, traceback):
        return False


def checked_model_input_ledger(owner: object) -> ModelInputLedgerView:
    """Borrow a real ledger without importing optional selected-backend code.

    Every genuine selected owner already loaded its canonical producer.
    Its profile and key proof remains the trusted opener's responsibility.
    This check accepts its exact class and own stored fields, not delegation.
    """
    from .firecracker import ProviderDenied
    from .model_broker import ModelLedger

    refusal = 'Complete model input evidence unavailable.'
    if issubclass(type(owner), ModelLedger):
        return _BorrowedModelInputLedger(owner, owner)
    producer = modules.get(__package__ + '.model_ledger_launch')
    selected = vars(producer).get('SelectedModelLedger') if type(producer) is ModuleType else None
    if selected is None or type(owner) is not selected:
        raise ProviderDenied(refusal)
    # __getattr__ delegates through ledger and can recurse on a malformed owner.
    fields = object.__getattribute__(owner, '__dict__')
    if (type(fields) is not dict or any(name not in fields or fields[name] is None
                                     for name in ('ledger', 'factory', 'guard'))):
        raise ProviderDenied(refusal)
    ledger = fields['ledger']
    if not issubclass(type(ledger), ModelLedger):
        raise ProviderDenied(refusal)
    return _BorrowedModelInputLedger(owner, ledger)
