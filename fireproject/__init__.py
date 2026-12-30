"""Public compatibility imports, kept lazy for the standard-library-only runner."""
from importlib import import_module

__all__ = ['ProjectService', 'ProjectRegistry', 'create_app', 'create_management_app', '__version__']
_EXPORTS = {
    'ProjectService': '.service',
    'ProjectRegistry': '.registry',
    'create_app': '.http',
    'create_management_app': '.management',
    '__version__': '.version',
}

def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(name)
    result = getattr(import_module(module, __name__), name)
    globals()[name] = result
    return result
