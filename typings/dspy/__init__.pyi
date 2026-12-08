from contextlib import AbstractContextManager
from typing import Any

from dspy import adapters as adapters
from dspy import clients as clients
from dspy import streaming as streaming
from dspy import utils as utils
from dspy.adapters import ChatAdapter as ChatAdapter
from dspy.clients.cache import Cache
from dspy.clients.lm import LM as LM
from dspy.dsp.utils.settings import settings as settings
from dspy.predict.chain_of_thought import ChainOfThought as ChainOfThought
from dspy.predict.predict import Predict as Predict
from dspy.primitives.module import Module as Module
from dspy.primitives.prediction import Prediction as Prediction
from dspy.signatures.signature import Signature as Signature
from dspy.streaming.streamify import streamify as streamify
from dspy.utils.exceptions import AdapterParseError as AdapterParseError

cache: Cache
configure = settings.configure

def context(**kwargs: Any) -> AbstractContextManager[None]: ...
def InputField(*, desc: str = ..., prefix: str = ..., format: Any = ..., **kwargs: Any) -> Any: ...
def OutputField(*, desc: str = ..., prefix: str = ..., format: Any = ..., **kwargs: Any) -> Any: ...
