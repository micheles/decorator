# #########################     LICENSE     ############################ #

# Copyright (c) 2005-2026, Michele Simionato
# All rights reserved.

# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:

#   Redistributions of source code must retain the above copyright
#   notice, this list of conditions and the following disclaimer.
#   Redistributions in bytecode form must reproduce the above copyright
#   notice, this list of conditions and the following disclaimer in
#   the documentation and/or other materials provided with the
#   distribution.

# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# HOLDERS OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT,
# INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING,
# BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS
# OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND
# ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR
# TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE
# USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH
# DAMAGE.

"""
Decorator module, see
https://github.com/micheles/decorator/blob/master/docs/documentation.md
for the documentation.
"""
import re
import sys
import inspect
import operator
import itertools
import functools
import copy
import types
from contextlib import _GeneratorContextManager
from collections import namedtuple
from inspect import (Parameter, isasyncgenfunction, iscoroutinefunction,
                     isgeneratorfunction)
from typing import Any, Callable, Dict, List, Optional
try:
    import annotationlib  # in Python 3.14+

    def inspect_sig(func, *, follow_wrapped=True):
        return inspect.signature(
            func, follow_wrapped=follow_wrapped,
            annotation_format=annotationlib.Format.FORWARDREF)

except ImportError:
    inspect_sig = inspect.signature

__version__ = '5.3.2'

DEF = re.compile(r'\s*def\s*([_\w][_\w\d]*)\s*\(')
POS = inspect.Parameter.POSITIONAL_OR_KEYWORD
EMPTY = inspect.Parameter.empty
FullArgSpec = namedtuple('FullArgSpec', [
    'args', 'varargs', 'varkw', 'defaults',
    'kwonlyargs', 'kwonlydefaults', 'annotations'
])


def getfullargspec(func):
    """
    A pure re-implementation of inspect.getfullargspec(func)
    built entirely on top of the modern inspect.signature API.
    This is needed to work around a python 3.14 forward references bug.
    """
    # like inspect.getfullargspec, do not follow the __wrapped__ chain
    return _fullargspec(inspect_sig(func, follow_wrapped=False))


def _fullargspec(sig):
    """
    Convert an inspect.Signature object into a FullArgSpec
    """
    args = []
    varargs = None
    varkw = None
    defaults_list = []
    kwonlyargs = []
    kwonlydefaults = {}
    annotations = {}

    # Process return annotation if it exists
    if sig.return_annotation is not inspect.Signature.empty:
        annotations['return'] = sig.return_annotation

    for name, param in sig.parameters.items():
        # Collect annotations for any parameter that defines one
        if param.annotation is not Parameter.empty:
            annotations[name] = param.annotation

        # Segment parameters by their operational "kind"
        if param.kind in (Parameter.POSITIONAL_ONLY,
                          Parameter.POSITIONAL_OR_KEYWORD):
            args.append(name)
            # Track defaults for standard positional arguments
            if param.default is not Parameter.empty:
                defaults_list.append(param.default)
            else:
                # Legacy behavior quirk: if a non-default argument follows a
                # defaulted positional-only argument, the previous defaults
                # are wiped
                defaults_list.clear()

        elif param.kind == Parameter.VAR_POSITIONAL:
            varargs = name

        elif param.kind == Parameter.KEYWORD_ONLY:
            kwonlyargs.append(name)
            if param.default is not Parameter.empty:
                kwonlydefaults[name] = param.default

        elif param.kind == Parameter.VAR_KEYWORD:
            varkw = name

    # Format output fields to match precise spec specifications
    defaults = tuple(defaults_list) if defaults_list else None
    kwonlydefaults = kwonlydefaults if kwonlydefaults else None

    return FullArgSpec(args, varargs, varkw, defaults, kwonlyargs,
                       kwonlydefaults, annotations)


# this is not used anymore in the core, but kept for backward compatibility
class FunctionMaker:
    """
    An object with the ability to create functions with a given signature.
    It has attributes name, doc, module, signature, defaults, dict and
    methods update and make.
    """

    # Atomic get-and-increment provided by the GIL
    _compile_count = itertools.count()

    # make pylint happy
    args: List[str] = []
    varargs = varkw = defaults = None
    kwonlyargs: List[str] = []
    kwonlydefaults: Optional[Dict[str, Any]] = None

    def __init__(self, func=None, name=None, signature=None,
                 defaults=None, doc=None, module=None, funcdict=None):
        self.shortsignature = signature
        if func:
            # func can be a class or a callable, but not an instance method
            self.name = func.__name__
            if self.name == '<lambda>':  # small hack for lambda functions
                self.name = '_lambda_'
            self.doc = func.__doc__
            self.module = func.__module__
            if inspect.isroutine(func) or isinstance(func, functools.partial):
                sig = inspect_sig(func, follow_wrapped=False)
                argspec = _fullargspec(sig)
                # in Python 3.14+ copy the deferred annotations without
                # evaluating them, since they can refer to undefined names
                self._annotate = getattr(func, '__annotate__', None)
                if self._annotate is None:
                    self.annotations = getattr(func, '__annotations__', {})
                for a in ('args', 'varargs', 'varkw', 'defaults', 'kwonlyargs',
                          'kwonlydefaults'):
                    setattr(self, a, getattr(argspec, a))
                for i, arg in enumerate(self.args):
                    setattr(self, 'arg%d' % i, arg)
                allargs = list(self.args)
                allshortargs = list(self.args)
                posonly_count = sum(
                    p.kind == Parameter.POSITIONAL_ONLY
                    for p in sig.parameters.values())
                if posonly_count:
                    allargs.insert(posonly_count, '/')
                if self.varargs:
                    allargs.append('*' + self.varargs)
                    allshortargs.append('*' + self.varargs)
                elif self.kwonlyargs:
                    allargs.append('*')  # single star syntax
                for a in self.kwonlyargs:
                    allargs.append('%s=None' % a)
                    allshortargs.append('{}={}'.format(a, a))
                if self.varkw:
                    allargs.append('**' + self.varkw)
                    allshortargs.append('**' + self.varkw)
                self.signature = ', '.join(allargs)
                self.shortsignature = ', '.join(allshortargs)
                self.dict = func.__dict__.copy()
        # func=None happens when decorating a caller
        if name:
            self.name = name
        if signature is not None:
            self.signature = signature
        if defaults:
            self.defaults = defaults
        if doc:
            self.doc = doc
        if module:
            self.module = module
        if funcdict:
            self.dict = funcdict
        # check existence required attributes
        assert hasattr(self, 'name')
        if not hasattr(self, 'signature'):
            raise TypeError('You are decorating a non function: %s' % func)

    def update(self, func, **kw):
        """
        Update the signature of func with the data in self
        """
        func.__name__ = self.name
        func.__doc__ = getattr(self, 'doc', None)
        func.__dict__ = getattr(self, 'dict', {})
        func.__defaults__ = self.defaults
        func.__kwdefaults__ = self.kwonlydefaults or None
        if hasattr(self, 'annotations'):
            func.__annotations__ = self.annotations
        if getattr(self, '_annotate', None) is not None:
            func.__annotate__ = self._annotate
        try:
            frame = sys._getframe(3)
        except AttributeError:  # for IronPython and similar implementations
            callermodule = '?'
        else:
            callermodule = frame.f_globals.get('__name__', '?')
        func.__module__ = getattr(self, 'module', callermodule)
        func.__dict__.update(kw)

    def make(self, src_templ, evaldict=None, addsource=False, **attrs):
        """
        Make a new function from a given template and update the signature
        """
        src = src_templ % vars(self)  # expand name and signature
        evaldict = evaldict or {}
        mo = DEF.search(src)
        if mo is None:
            raise SyntaxError('not a valid function template\n%s' % src)
        name = mo.group(1)  # extract the function name
        # keyword-only arguments appear in the shortsignature as "name=name":
        # split on "=" to compare the bare name with the reserved names below
        names = set([name] + [arg.strip(' *').split('=')[0].strip(' *')
                              for arg in self.shortsignature.split(',')])
        for n in names:
            if n in ('_func_', '_call_'):
                raise NameError('{} is overridden in\n{}'.format(n, src))

        if not src.endswith('\n'):  # add a newline for old Pythons
            src += '\n'

        # Ensure each generated function has a unique filename for profilers
        # (such as cProfile) that depend on the tuple of (<filename>,
        # <definition line>, <function name>) being unique.
        filename = '<decorator-gen-%d>' % next(self._compile_count)
        try:
            code = compile(src, filename, 'single')
            exec(code, evaldict)
        except Exception:
            print('Error in generated code:', file=sys.stderr)
            print(src, file=sys.stderr)
            raise
        func = evaldict[name]
        if addsource:
            attrs['__source__'] = src
        self.update(func, **attrs)
        return func

    @classmethod
    def create(cls, obj, body, evaldict, defaults=None,
               doc=None, module=None, addsource=True, **attrs):
        """
        Create a function from the strings name, signature and body.
        evaldict is the evaluation dictionary. If addsource is true an
        attribute __source__ is added to the result. The attributes attrs
        are added, if any.
        """
        if isinstance(obj, str):  # "name(signature)" or "name(signature) -> ret"
            name, rest = obj.strip().split('(', 1)
            # split the argument list from an optional return annotation;
            # the argument list ends at the last right parens
            signature, _, return_annotation = rest.rpartition(')')
            func = None
        else:  # a function
            name = None
            signature = None
            return_annotation = ''
            func = obj
        self = cls(func, name, signature, defaults, doc, module)
        self.return_annotation = return_annotation  # e.g. " -> int"
        ibody = '\n'.join('    ' + line for line in body.splitlines())
        caller = evaldict.get('_call_')  # when called from `decorate`
        if caller and iscoroutinefunction(caller):
            body = ('async def %(name)s(%(signature)s)'
                    '%(return_annotation)s:\n' + ibody)
            body = re.sub(r'\breturn\b', 'return await', body)
        else:
            body = ('def %(name)s(%(signature)s)'
                    '%(return_annotation)s:\n' + ibody)
        return self.make(body, evaldict, addsource, **attrs)


def fix(args, kwargs, sig):
    """
    Fix args and kwargs to be consistent with the signature
    """
    ba = sig.bind(*args, **kwargs)
    ba.apply_defaults()  # needed for test_dan_schult
    return ba.args, ba.kwargs


def decorate(func, caller, extras=(), kwsyntax=False):
    """
    Decorates a function/generator/coroutine using a caller.
    If kwsyntax is True calling the decorated functions with keyword
    syntax will pass the named arguments inside the ``kw`` dictionary,
    even if such argument are positional, similarly to what functools.wraps
    does. By default kwsyntax is False and the the arguments are untouched.
    """
    sig = inspect_sig(func)
    func = _named_partial(func, sig)
    fun: Callable[..., Any]
    if iscoroutinefunction(caller):
        async def async_fun(*args, **kw):
            if not kwsyntax:
                args, kw = fix(args, kw, sig)
            return await caller(func, *(extras + args), **kw)
        fun = async_fun
    elif isgeneratorfunction(caller):
        def generator_fun(*args, **kw):
            if not kwsyntax:
                args, kw = fix(args, kw, sig)
            return (yield from caller(func, *(extras + args), **kw))
        fun = generator_fun
    else:
        def sync_fun(*args, **kw):
            if not kwsyntax:
                args, kw = fix(args, kw, sig)
            return caller(func, *(extras + args), **kw)
        fun = sync_fun
    return _copy_metadata(func, fun, sig)


def _named_partial(func, sig):
    # Give to a copy of a partial object the metadata of the inner function
    if isinstance(func, functools.partial):
        func = copy.copy(func)
        func.__dict__ = func.__dict__.copy()
        func = functools.update_wrapper(func, func.func)
        func.__dict__['__signature__'] = sig
    return func


def _copy_metadata(func, fun, sig):
    # Copy the metadata from the original function to the decorated function
    fun.__doc__ = func.__doc__
    fun.__signature__ = sig
    fun.__qualname__ = getattr(func, '__qualname__', type(func).__qualname__)
    # builtin functions like defaultdict.__setitem__ lack many attributes
    try:
        fun.__defaults__ = func.__defaults__
    except AttributeError:
        pass
    try:
        fun.__kwdefaults__ = func.__kwdefaults__
    except AttributeError:
        pass
    try:
        fun.__annotations__ = func.__annotations__
    except (AttributeError, NameError):
        pass
    try:
        fun.__module__ = func.__module__
    except AttributeError:
        pass
    fun.__name__ = getattr(func, '__name__', type(func).__name__)
    try:
        fun.__dict__.update(func.__dict__)
    except AttributeError:
        pass
    fun.__wrapped__ = func
    return fun


def decoratorx(caller):
    """
    A version of "decorator" implemented via "exec" and not via the
    Signature object. Use this if you are want to preserve the `.__code__`
    object properties (https://github.com/micheles/decorator/issues/129).
    """
    def dec(func):
        return FunctionMaker.create(
            func,
            "return _call_(_func_, %(shortsignature)s)",
            dict(_call_=caller, _func_=func),
            __wrapped__=func, __qualname__=func.__qualname__)
    return dec


def decorator(caller, _func=None, kwsyntax=False):
    """
    decorator(caller) converts a caller function into a decorator
    """
    if _func is not None:  # return a decorated function
        # this is obsolete behavior; you should use decorate instead
        return decorate(_func, caller, (), kwsyntax)
    # else return a decorator function
    sig = inspect_sig(caller)
    dec_params = [p for p in sig.parameters.values() if p.kind is POS]

    def dec(func=None, *args, **kw):
        na = len(args) + 1
        allowed = {p.name for p in dec_params[na:] if p.default is not EMPTY}
        for name in kw:
            if name not in allowed:  # would be silently ignored
                raise TypeError(
                    '%s() got an unexpected keyword argument %r'
                    % (dec.__name__, name))
        extras = args + tuple(kw.get(p.name, p.default)
                              for p in dec_params[na:]
                              if p.default is not EMPTY)
        if func is None:
            return lambda func: decorate(func, caller, extras, kwsyntax)
        else:
            return decorate(func, caller, extras, kwsyntax)
    dec.__signature__ = sig.replace(parameters=dec_params)
    dec.__name__ = caller.__name__
    dec.__doc__ = caller.__doc__
    dec.__qualname__ = caller.__qualname__
    dec.__kwdefaults__ = getattr(caller, '__kwdefaults__', None)
    dec.__dict__.update(caller.__dict__)
    dec.__wrapped__ = caller
    return dec


# ####################### contextmanager ####################### #


def _isiterablecoroutine(func):
    # True for the generators decorated with types.coroutine
    code = getattr(func, '__code__', None)
    return bool(code and code.co_flags & inspect.CO_ITERABLE_COROUTINE)


def _is_kind(predicate, func):
    # Apply the predicate to functions, partials and callable instances
    while isinstance(func, functools.partial):
        func = func.func
    return predicate(func) or predicate(getattr(type(func), '__call__', None))


class ContextManager(_GeneratorContextManager):
    def __init__(self, g, *a, **k):
        _GeneratorContextManager.__init__(self, g, a, k)

    def _new(self):
        # a generator context manager can be used only once
        return self.__class__(self.func, *self.args, **self.kwds)

    def __call__(self, func):
        # Coroutines and generators run their body after the call, so the
        # context must be managed by a caller of the same kind
        if _is_kind(isasyncgenfunction, func):
            return self._decorate_asyncgen(func)
        elif _is_kind(iscoroutinefunction, func):
            async def async_caller(f, *a, **k):
                with self._new():
                    return await f(*a, **k)
            return decorate(func, async_caller)
        elif _is_kind(isgeneratorfunction, func):
            def gen_caller(f, *a, **k):
                with self._new():
                    return (yield from f(*a, **k))
            fun = decorate(func, gen_caller)
            if _is_kind(_isiterablecoroutine, func):
                fun = types.coroutine(fun)  # keep it awaitable
            return fun

        def caller(f, *a, **k):
            with self._new():
                return f(*a, **k)
        return decorate(func, caller)

    def _decorate_asyncgen(self, func):
        sig = inspect_sig(func)
        func = _named_partial(func, sig)

        async def fun(*args, **kw):
            args, kw = fix(args, kw, sig)
            with self._new():
                # there is no "yield from" for async generators, so values
                # and exceptions must be forwarded to the body by hand
                agen = func(*args, **kw)
                try:
                    item = await agen.__anext__()
                    while True:
                        try:
                            value = yield item
                        except GeneratorExit:
                            raise
                        except BaseException as exc:
                            item = await agen.athrow(exc)
                        else:
                            item = await agen.asend(value)  # codespell:ignore asend
                except StopAsyncIteration:
                    pass
                finally:  # clean up the body before exiting the context
                    await agen.aclose()
        return _copy_metadata(func, fun, sig)


_contextmanager = decorator(ContextManager)


def contextmanager(func):
    # Enable Pylint config: contextmanager-decorators=decorator.contextmanager
    return _contextmanager(func)


# ############################ dispatch_on ############################ #

def append(a, vancestors):
    """
    Append ``a`` to the list of the virtual ancestors, unless it is already
    included.
    """
    add = True
    for j, va in enumerate(vancestors):
        if issubclass(va, a):
            add = False
            break
        if issubclass(a, va):
            vancestors[j] = a
            add = False
    if add:
        vancestors.append(a)


def _virtual_mro(t, va):
    """
    Return the MRO that a class with bases ``(t, va)`` would have, without
    the class itself. The C3 linearization is computed directly, since
    creating such a class is impossible when ``t`` is final (like ``range``,
    ``memoryview`` or ``bool``) or its metaclass conflicts with the one
    of ``va`` (like for enums), and it would have side effects if ``t``
    defines ``__init_subclass__``.
    """
    seqs = [list(t.__mro__), list(va.__mro__), [t, va]]
    mro = []
    while True:
        seqs = [seq for seq in seqs if seq]
        if not seqs:
            return mro
        for seq in seqs:  # look for a head not in the tail of any sequence
            head = seq[0]
            if not any(head in s[1:] for s in seqs):
                break
        else:
            raise RuntimeError('Inconsistent MRO for {} with virtual '
                               'ancestor {}'.format(t, va))
        mro.append(head)
        for seq in seqs:
            if seq[0] is head:
                del seq[0]


# inspired from simplegeneric by P.J. Eby and functools.singledispatch
def dispatch_on(*dispatch_args):
    """
    Factory of decorators turning a function into a generic function
    dispatching on the given arguments.
    """
    assert dispatch_args, 'No dispatch args passed'
    dispatch_str = '(%s,)' % ', '.join(dispatch_args)

    def check(arguments, wrong=operator.ne, msg=''):
        """Make sure one passes the expected number of arguments"""
        if wrong(len(arguments), len(dispatch_args)):
            raise TypeError('Expected %d arguments, got %d%s' %
                            (len(dispatch_args), len(arguments), msg))

    def gen_func_dec(func):
        """Decorator turning a function into a generic function"""

        # first check the dispatch arguments
        argspec = getfullargspec(func)
        argset = set(argspec.args + argspec.kwonlyargs)
        kwonly_dispatch_args = set(dispatch_args).intersection(argspec.kwonlyargs)
        if not set(dispatch_args) <= argset:
            raise NameError('Unknown dispatch arguments %s' % dispatch_str)

        typemap = {}

        def vancestors(*types):
            """
            Get a list of sets of virtual ancestors for the given types
            """
            check(types)
            ras = [[] for _ in range(len(dispatch_args))]
            for types_ in typemap:
                for t, type_, ra in zip(types, types_, ras):
                    if issubclass(t, type_) and type_ not in t.__mro__:
                        append(type_, ra)
            return [set(ra) for ra in ras]

        def ancestors(*types):
            """
            Get a list of virtual MROs, one for each type
            """
            check(types)
            lists = []
            for t, vas in zip(types, vancestors(*types)):
                n_vas = len(vas)
                if t is object:
                    # object instances use the default implementation:
                    # object comes first in its own MRO, so it cannot have
                    # a virtual ancestor like Hashable after it
                    mro = [object]
                elif n_vas > 1:
                    raise RuntimeError(
                        'Ambiguous dispatch for {}: {}'.format(t, vas))
                elif n_vas == 1:
                    va, = vas
                    mro = _virtual_mro(t, va)
                else:
                    # not t.mro(), which is unbound when t is a metaclass
                    mro = list(t.__mro__)
                lists.append(mro[:-1])  # discard object
            return lists

        def register(*types):
            """
            Decorator to register an implementation for the given types
            """
            check(types)

            def dec(f):
                argspec = getfullargspec(f)
                check(argspec.args + [arg for arg in argspec.kwonlyargs
                                      if arg in kwonly_dispatch_args],
                      operator.lt, ' in ' + f.__name__)
                typemap[types] = f
                return f
            return dec

        def dispatch_info(*types):
            """
            An utility to introspect the dispatch algorithm
            """
            check(types)
            lst = []
            for ancs in itertools.product(*ancestors(*types)):
                lst.append(tuple(a.__name__ for a in ancs))
            return lst

        def _dispatch(dispatch_args, /, *args, **kw):
            types = tuple(map(type, dispatch_args))
            f = typemap.get(types)  # fast path
            if f is not None:
                return f(*args, **kw)
            combinations = itertools.product(*ancestors(*types))
            next(combinations, None)  # the first one has been already tried
            for types_ in combinations:
                f = typemap.get(types_)
                if f is not None:
                    return f(*args, **kw)

            # else call the default implementation
            return func(*args, **kw)

        # The generated function must not shadow its own dispatch helper.
        used_names = argset.union(argspec.kwonlyargs,
                                  (argspec.varargs, argspec.varkw, func.__name__))
        helper_name = '_f_'
        while helper_name in used_names:
            helper_name += '_'
        return FunctionMaker.create(
            func, 'return %s(%s, %%(shortsignature)s)' % (helper_name, dispatch_str),
            {helper_name: _dispatch}, register=register, default=func,
            typemap=typemap, vancestors=vancestors, ancestors=ancestors,
            dispatch_info=dispatch_info, __wrapped__=func)

    gen_func_dec.__name__ = 'dispatch_on' + dispatch_str
    return gen_func_dec
