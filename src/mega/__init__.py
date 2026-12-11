from .errors import (MegaError, RequestError, TransferCancelled,  # noqa
                     ValidationError)
from .mega import Mega  # noqa

__version__ = '2.1.1'
__all__ = ['Mega', 'MegaError', 'RequestError', 'TransferCancelled',
           'ValidationError', '__version__']
