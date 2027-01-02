import sys
import doctest
import unittest
import enum
import decimal
import inspect
import functools
import asyncio
import types
from collections import defaultdict, ChainMap, abc as c
from decorator import (dispatch_on, contextmanager, decorator, decoratorx,
                       FunctionMaker, getfullargspec)
try:
    from . import documentation as doc  # good with pytest
except ImportError:
    import documentation as doc  # good with `python src/tests/test.py`
from typing import TYPE_CHECKING  # introduced in 3.5
if TYPE_CHECKING:  # only inside mypy
    from collections.abc import Sequence
PYVER = sys.version_info[:2]


@contextmanager
def assertRaises(etype):
    """This works in Python 2.6 too"""
    try:
        yield
    except etype:
        pass
    else:
        raise Exception('Expected %s' % etype.__name__)


@decorator
async def before_after(coro, *args, **kwargs):
    return "<before>" + (await coro(*args, **kwargs)) + "<after>"


@decorator
def coro_to_func(coro, *args, **kw):
    return asyncio.run(coro(*args, **kw))


class CoroutineTestCase(unittest.TestCase):
    def test_before_after(self):
        @before_after
        async def coro(x):
            return x
        self.assertTrue(inspect.iscoroutinefunction(coro))
        out = asyncio.run(coro('x'))
        self.assertEqual(out, '<before>x<after>')

    def test_coro_to_func(self):
        @coro_to_func
        async def coro(x):
            return x
        self.assertFalse(inspect.iscoroutinefunction(coro))
        self.assertEqual(coro('x'), 'x')


def gen123():
    yield 1
    yield 2
    yield 3


class GeneratorCallerTestCase(unittest.TestCase):
    def test_gen123(self):
        @decorator
        def square(func, *args, **kw):
            for x in gen123():
                yield x * x
        new = square(gen123)
        self.assertTrue(inspect.isgeneratorfunction(new))
        self.assertEqual(list(new()), [1, 4, 9])

    def test_generator_return_value(self):
        @decorator
        def identity(func, *args, **kw):
            return (yield from func(*args, **kw))

        @identity
        def numbers():
            yield 1
            return 42

        gen = numbers()
        self.assertEqual(next(gen), 1)
        with self.assertRaises(StopIteration) as caught:
            next(gen)
        self.assertEqual(caught.exception.value, 42)


class ContextManagerDeferredTestCase(unittest.TestCase):
    # The context must wrap the execution of the body, not just the call
    # that creates a coroutine / generator / async generator object.
    def make_guard(self, events):
        @contextmanager
        def guard(name):
            events.append("enter " + name)
            try:
                yield
            finally:
                events.append("exit " + name)
        return guard

    def test_sync_unchanged(self):
        events = []
        guard = self.make_guard(events)

        @guard("sync")
        def sync_fn(x):
            events.append("body sync")
            return x + 1

        self.assertEqual(sync_fn(1), 2)
        self.assertEqual(events, ["enter sync", "body sync", "exit sync"])
        self.assertEqual(str(inspect.signature(sync_fn)), "(x)")

    def test_async_body_runs_inside_context(self):
        events = []
        guard = self.make_guard(events)

        @guard("async")
        async def async_fn(x):
            events.append("body async")
            return x + 2

        self.assertTrue(inspect.iscoroutinefunction(async_fn))
        coro = async_fn(1)
        self.assertEqual(events, [])
        self.assertEqual(asyncio.run(coro), 3)
        self.assertEqual(events, ["enter async", "body async", "exit async"])
        self.assertEqual(str(inspect.signature(async_fn)), "(x)")

    def test_generator_body_runs_inside_context(self):
        events = []
        guard = self.make_guard(events)

        @guard("gen")
        def gen_fn(x):
            events.append("body gen")
            yield x + 3
            return 42

        self.assertTrue(inspect.isgeneratorfunction(gen_fn))
        gen = gen_fn(1)
        self.assertEqual(events, [])
        self.assertEqual(next(gen), 4)
        self.assertEqual(events, ["enter gen", "body gen"])
        with self.assertRaises(StopIteration) as caught:
            next(gen)
        self.assertEqual(caught.exception.value, 42)
        self.assertEqual(events, ["enter gen", "body gen", "exit gen"])
        self.assertEqual(str(inspect.signature(gen_fn)), "(x)")

    def test_async_generator_body_runs_inside_context(self):
        events = []
        guard = self.make_guard(events)

        @guard("agen")
        async def agen_fn(x):
            events.append("body agen")
            yield x + 4

        self.assertTrue(inspect.isasyncgenfunction(agen_fn))

        async def collect():
            agen = agen_fn(1)
            self.assertEqual(events, [])
            return [item async for item in agen]

        self.assertEqual(asyncio.run(collect()), [5])
        self.assertEqual(events, ["enter agen", "body agen", "exit agen"])
        self.assertEqual(str(inspect.signature(agen_fn)), "(x)")

    def test_async_generator_closed_early(self):
        # aclose must clean up the body first and then exit the context
        events = []
        guard = self.make_guard(events)

        @guard("agen")
        async def agen_fn():
            try:
                yield 1
                yield 2
            finally:
                events.append("cleanup agen")

        async def main():
            agen = agen_fn()
            self.assertEqual(await agen.__anext__(), 1)
            await agen.aclose()
            events.append("closed")

        asyncio.run(main())
        self.assertEqual(
            events, ["enter agen", "cleanup agen", "exit agen", "closed"])

    def test_async_generator_send_and_throw(self):
        # values and exceptions must reach the body
        events = []
        guard = self.make_guard(events)

        @guard("agen")
        async def echo():
            value = yield "start"
            while value != "stop":
                try:
                    value = yield value
                except KeyError:
                    value = "caught"

        async def main():
            agen = echo()
            self.assertEqual(await agen.__anext__(), "start")
            self.assertEqual(await agen.asend("hi"), "hi")  # codespell:ignore asend
            self.assertEqual(await agen.athrow(KeyError()), "caught")
            with self.assertRaises(StopAsyncIteration):
                await agen.asend("stop")  # codespell:ignore asend

            agen = echo()
            await agen.__anext__()
            with self.assertRaisesRegex(ValueError, "not caught"):
                await agen.athrow(ValueError("not caught"))

        asyncio.run(main())
        self.assertEqual(events, ["enter agen", "exit agen"] * 2)

    def test_generator_send_throw_and_close(self):
        events = []
        guard = self.make_guard(events)

        @guard("gen")
        def echo():
            value = yield "start"
            try:
                while True:
                    try:
                        value = yield value
                    except KeyError:
                        value = "caught"
            finally:
                events.append("cleanup gen")

        gen = echo()
        self.assertEqual(next(gen), "start")
        self.assertEqual(gen.send("hi"), "hi")
        self.assertEqual(gen.throw(KeyError()), "caught")
        gen.close()
        self.assertEqual(events, ["enter gen", "cleanup gen", "exit gen"])

    def test_cancelled_coroutine(self):
        events = []
        guard = self.make_guard(events)

        @guard("async")
        async def sleep():
            try:
                await asyncio.sleep(60)
            finally:
                events.append("cleanup async")

        async def main():
            task = asyncio.ensure_future(sleep())
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(main())
        self.assertEqual(
            events, ["enter async", "cleanup async", "exit async"])

    def test_types_coroutine_is_awaitable(self):
        events = []
        guard = self.make_guard(events)

        @guard("coro")
        @types.coroutine
        def coro(x):
            yield from asyncio.sleep(0).__await__()
            events.append("body coro")
            return x

        async def main():
            return await coro(5)

        self.assertEqual(asyncio.run(main()), 5)
        self.assertEqual(events, ["enter coro", "body coro", "exit coro"])

    def test_callable_instances_and_partials(self):
        events = []
        guard = self.make_guard(events)

        class Async:
            async def __call__(self, x, y):
                events.append("body")
                return x + y

        class AsyncGen:
            async def __call__(self, x, y):
                events.append("body")
                yield x + y

        class Gen:
            def __call__(self, x, y):
                events.append("body")
                yield x + y

        async def first(agen):
            return [item async for item in agen]

        for make in (lambda obj: obj, lambda obj: functools.partial(obj, 1)):
            args = (2,) if isinstance(make(Gen()), functools.partial) else (1, 2)
            fun = guard("x")(make(Async()))
            self.assertTrue(inspect.iscoroutinefunction(fun))
            self.assertEqual(asyncio.run(fun(*args)), 3)
            fun = guard("x")(make(AsyncGen()))
            self.assertTrue(inspect.isasyncgenfunction(fun))
            self.assertEqual(asyncio.run(first(fun(*args))), [3])
            fun = guard("x")(make(Gen()))
            self.assertTrue(inspect.isgeneratorfunction(fun))
            self.assertEqual(list(fun(*args)), [3])
        self.assertEqual(events, ["enter x", "body", "exit x"] * 6)

        # a class is not a coroutine function, even if its instances are
        self.assertIsInstance(guard("class")(Async)(), Async)

    def test_async_generator_caller_unchanged(self):
        # plain decorators return the async generator of the caller
        @decorator
        async def caller(func, *args, **kw):
            value = yield "first"
            yield value

        @caller
        def fun(x):
            pass

        async def main():
            agen = fun(1)
            self.assertEqual(await agen.__anext__(), "first")
            self.assertEqual(await agen.asend("sent"), "sent")  # codespell:ignore asend

        asyncio.run(main())
        with self.assertRaises(TypeError):
            fun()  # wrong arguments are rejected by the call

    def test_async_exception_still_exits_context(self):
        events = []
        guard = self.make_guard(events)

        @guard("async")
        async def boom():
            events.append("body async")
            raise ValueError("boom")

        with self.assertRaises(ValueError):
            asyncio.run(boom())
        self.assertEqual(events, ["enter async", "body async", "exit async"])


class DocumentationTestCase(unittest.TestCase):
    def test(self):
        err = doctest.testmod(doc)[0]
        self.assertEqual(err, 0)

    def test_copy_dunder_attrs(self):
        traced = doc.trace(doc.foo)
        self.assertIn('documentation', traced.__module__)
        self.assertEqual(traced.__annotations__, {})
        self.assertEqual(traced.__defaults__, (None,))

    def test_singledispatch1(self):
        with assertRaises(RuntimeError):
            doc.singledispatch_example1()

    def test_singledispatch2(self):
        doc.singledispatch_example2()

    def test_context_manager(self):

        @contextmanager
        def before_after(before, after):
            print(before)
            yield
            print(after)

        @before_after('BEFORE', 'AFTER')
        def hello_user(user):
            print('hello %s' % user)

        argspec = inspect.getfullargspec(hello_user)
        self.assertEqual(argspec.args, ['user'])


class ExtraTestCase(unittest.TestCase):
    def test_stacked_wrapped(self):
        @decorator
        def increment(func, *args, **kwargs):
            return func(*args, **kwargs) + 1

        def original(value):
            return value

        first = increment(original)
        second = increment(first)
        self.assertEqual(second(3), 5)
        self.assertIs(second.__wrapped__, first)
        self.assertEqual(second.__wrapped__(3), 4)
        self.assertIs(inspect.unwrap(second, stop=lambda f: f is first), first)
        self.assertIs(inspect.unwrap(second), original)

    def test_wrapped_caller(self):
        def caller(func, *args, **kwargs):
            return func(*args, **kwargs)

        @functools.wraps(caller)
        def wrapped_caller(*args, **kwargs):
            return caller(*args, **kwargs)

        dec = decorator(wrapped_caller)
        self.assertIs(dec.__wrapped__, wrapped_caller)
        self.assertIs(dec.__wrapped__.__wrapped__, caller)

    def test_qualname(self):
        self.assertEqual(doc.operation1.__qualname__, 'operation1')

    def test_callable_instance(self):
        class Lookup:
            __slots__ = ()

            def __call__(self, index, *, offset=1):
                return index + offset

        @decorator
        def identity(func, *args, **kwargs):
            return func(*args, **kwargs)

        lookup = Lookup()
        wrapped = identity(lookup)
        self.assertEqual(wrapped(2), 3)
        self.assertEqual(wrapped(2, offset=5), 7)
        self.assertEqual(inspect.signature(wrapped), inspect.signature(lookup))
        self.assertEqual(wrapped.__name__, Lookup.__name__)
        self.assertEqual(wrapped.__qualname__, Lookup.__qualname__)
        self.assertIs(wrapped.__wrapped__, lookup)

    def test_signature(self):
        sig = inspect.signature(doc.f1)
        self.assertEqual(str(sig), '(x)')

    def test_return_annotation(self):
        # see https://github.com/micheles/decorator/issues/138
        def add(a, b):
            return a + b

        # a signature string without a return annotation still works
        add2 = FunctionMaker.create(
            'add2(a: int, b: int)', 'return add(a, b)',
            evaldict={'add': add})
        self.assertEqual(add2(6, 8), 14)
        self.assertEqual(add2.__annotations__, {'a': int, 'b': int})

        # a signature string with a return annotation must not raise
        add3 = FunctionMaker.create(
            'add3(a: int, b: int) -> int', 'return add(a, b)',
            evaldict={'add': add})
        self.assertEqual(add3(6, 8), 14)
        self.assertEqual(
            add3.__annotations__, {'a': int, 'b': int, 'return': int})
        self.assertEqual(str(inspect.signature(add3)), '(a: int, b: int) -> int')

        # return annotation without parameter annotations is also preserved
        f = FunctionMaker.create('f(a) -> int', 'return a', {})
        self.assertEqual(f.__annotations__, {'return': int})
        self.assertEqual(str(inspect.signature(f)), '(a) -> int')

    def test_decoratorx_reserved_keyword_only_names(self):
        # _func_ and _call_ are used internally by the generated function
        def f1(*, _func_=None):
            pass

        def f2(*, _call_=None):
            pass

        for func in (f1, f2):
            with self.subTest(func=func.__name__):
                with self.assertRaisesRegex(NameError, 'is overridden in'):
                    decoratorx(lambda f, *a, **k: f(*a, **k))(func)

    def test_decoratorx_positional_only_parameters(self):
        @decoratorx
        def identity(func, *args, **kwargs):
            return func(*args, **kwargs)

        @identity
        def target(a, /, b=2, *, c=3):
            return a + b + c

        self.assertEqual(target.__code__.co_posonlyargcount, 1)
        self.assertEqual(target(1), 6)
        self.assertEqual(target(1, b=4, c=5), 10)
        with self.assertRaises(TypeError):
            target(a=1)

        @identity
        def kwtarget(a, /, **kw):
            return a, kw

        # a positional-only name can also be passed in **kw
        self.assertEqual(kwtarget(1, a=2), (1, {'a': 2}))

    def test_getfullargspec_does_not_follow_wrapped(self):
        # see https://github.com/micheles/decorator/pull/197
        def original(hidden):
            return hidden

        @functools.wraps(original)
        def wrapper(actual, optional=3, *items, flag=True, **options):
            return actual, optional, items, flag, options

        self.assertEqual(getfullargspec(wrapper),
                         inspect.getfullargspec(wrapper))
        wrapper.__wrapped__ = wrapper  # a cycle is not a problem
        self.assertEqual(getfullargspec(wrapper),
                         inspect.getfullargspec(wrapper))

    def test_wrapped_functions_keep_their_signature(self):
        def original(hidden):
            return hidden

        @functools.wraps(original)
        def wrapper(actual, optional=3):
            return actual + optional

        @decoratorx
        def double(func, *args, **kw):
            return func(*args, **kw) * 2

        self.assertEqual(double(wrapper)(actual=2), 10)
        self.assertEqual(double(wrapper)(2, 5), 14)

        generic = dispatch_on('actual')(wrapper)

        @generic.register(str)
        def generic_str(actual, optional=3):
            return actual * optional

        self.assertEqual(generic(1), 4)
        self.assertEqual(generic('x'), 'xxx')

    def test_dispatch_on_keeps_dispatch_args_keyword(self):
        # a keyword named like the wrapper's internal parameter must reach
        # the wrapped function through **kwargs
        def original(dispatch_args, /, **kwargs):
            return dispatch_args, kwargs

        generic = dispatch_on('dispatch_args')(original)
        self.assertEqual(generic(1, dispatch_args=2),
                         original(1, dispatch_args=2))

    def test_unique_filenames(self):
        @decorator
        def d1(f, *args, **kwargs):
            return f(*args, **kwargs)

        @decorator
        def d2(f, *args, **kwargs):
            return f(*args, **kwargs)

        @d1
        def f1(x, y, z):
            pass

        @d2
        def f2(x, y, z):
            pass

        f1_orig = f1

        @d1
        def f1(x, y, z):
            pass

        self.assertEqual(d1.__code__.co_filename,
                         d2.__code__.co_filename)
        self.assertEqual(f1.__code__.co_filename,
                         f2.__code__.co_filename)
        self.assertEqual(f1_orig.__code__.co_filename,
                         f1.__code__.co_filename)

    def test_no_first_arg(self):
        @decorator
        def example(*args, **kw):
            return args[0](*args[1:], **kw)

        @example
        def func(**kw):
            "Docstring"
            return kw

        # there is no confusion when passing args as a keyword argument
        self.assertEqual(func(args='a'), {'args': 'a'})
        self.assertEqual(func.__doc__, "Docstring")

    def test_decorator_factory(self):
        # similar to what IPython is doing in traitlets.config.application
        @decorator
        def catch_config_error(method, app, *args, **kwargs):
            return method(app)
        catch_config_error(lambda app, **kw: None)(1)

    def test_decorator_factory_unexpected_keyword(self):
        @decorator
        def add(func, offset=0, *args, **kw):
            return offset + func(*args, **kw)

        self.assertEqual(add(offset=5)(lambda: 10)(), 15)
        with self.assertRaisesRegex(TypeError, r"add\(\).*'unknown'"):
            add(unknown=5)
        with self.assertRaisesRegex(TypeError, r"add\(\).*'offset'"):
            add(None, 5, offset=6)  # already passed positionally

    def test_decorator_factory_keyword_only(self):
        @decorator
        def add(func, *args, offset=1, **kw):
            return offset + func(*args, **kw)

        # the default can be used, but not changed from the factory
        self.assertEqual(add(lambda: 10)(), 11)
        self.assertEqual(add()(lambda: 10)(), 11)
        with self.assertRaisesRegex(TypeError, r"add\(\).*'offset'"):
            add(offset=5)

    def test_decorator_factory_no_default(self):
        @decorator
        def call(func, a, *args):
            return func(a, *args)

        self.assertEqual(call(lambda a: a)(1), 1)
        with self.assertRaisesRegex(TypeError, r"call\(\).*'a'"):
            call(a=5)

    def test_add1(self):
        # similar to what IPython is doing in traitlets.config.application
        @decorator
        def add(func, const=1, *args, **kwargs):
            return const + func(*args, **kwargs)

        def f(x):
            return x
        self.assertEqual(add(f, 2)(0), 2)

    def test_dan_schult(self):
        # see https://github.com/micheles/decorator/issues/120
        @decorator
        def prnt(func, index=0, *args, **kw):
            print(args[index])
            return func(*args, **kw)

        @prnt(index=2)  # print the value of the third argument
        def f(a, b, c=None):
            return [a, b, c]

        self.assertEqual(f(0, 1), [0, 1, None])

    def test_slow_wrapper(self):
        # see https://github.com/micheles/decorator/issues/123
        dd = defaultdict(list)
        doc.trace(defaultdict.__setitem__)(dd, 'x', [1])
        self.assertEqual(dd['x'], [1])
        doc.trace(defaultdict.__delitem__)(dd, 'x')
        self.assertEqual(dd['x'], [])
        # NB: defaultdict.__getitem__ has no signature and cannot be
        # decorated in CPython, while it is regular in PyPy


# ################### test dispatch_on ############################# #
# adapted from test_functools in Python 3.5
singledispatch = dispatch_on('obj')


class TestSingleDispatch(unittest.TestCase):
    def test_dispatch_helper_name_collides_with_parameters(self):
        def positional(obj, _f_, /):
            return obj, _f_

        def keyword_only(obj, *, _f_):
            return obj, _f_

        def variadic(obj, *_f_):
            return obj, _f_

        def keyword_variadic(obj, **_f_):
            return obj, _f_

        for original, args, kwargs, expected in (
                (positional, ('x', 2), {}, ('x', 2)),
                (keyword_only, ('x',), {'_f_': 2}, ('x', 2)),
                (variadic, ('x', 2, 3), {}, ('x', (2, 3))),
                (keyword_variadic, ('x',), {'key': 2}, ('x', {'key': 2}))):
            with self.subTest(original=original.__name__):
                g = singledispatch(original)
                self.assertEqual(inspect.signature(g), inspect.signature(original))
                self.assertEqual(g(*args, **kwargs), expected)

    def test_dispatch_helper_name_collides_with_function_name(self):
        @singledispatch
        def _f_(obj, _f__):
            return 'base', obj, _f__

        @_f_.register(int)
        def g_int(obj, _f__):
            return 'int', obj, _f__

        self.assertEqual(_f_('x', 2), ('base', 'x', 2))
        self.assertEqual(_f_(1, 2), ('int', 1, 2))

    def test_positional_dispatch_rejects_keyword_only_implementation(self):
        @singledispatch
        def render(obj):
            return obj

        def render_int(*, obj):
            return obj

        with self.assertRaises(TypeError):
            render.register(int)(render_int)

    def test_keyword_only_dispatch(self):
        @dispatch_on('value')
        def render(label, *, value):
            return 'default', label, value

        @render.register(int)
        def render_int(label, *, value):
            return 'int', label, value

        self.assertEqual(render('example', value=2), ('int', 'example', 2))
        self.assertEqual(render('example', value='text'),
                         ('default', 'example', 'text'))
        self.assertEqual(inspect.signature(render),
                         inspect.signature(render.default))
        with self.assertRaises(TypeError):
            render('example', 2)

    def test_only_keyword_dispatch_with_default(self):
        @dispatch_on('value')
        def render(*, value=0):
            return 'default', value

        @render.register(int)
        def render_int(*, value):
            return 'int', value

        self.assertEqual(render(), ('int', 0))
        self.assertEqual(render(value=2), ('int', 2))
        self.assertEqual(render(value='text'), ('default', 'text'))
        self.assertEqual(inspect.signature(render),
                         inspect.signature(render.default))
        with self.assertRaises(NameError):
            dispatch_on('missing')(render.default)
        with self.assertRaises(TypeError):
            render.register(int)(lambda: None)

    def test_multiple_dispatch_with_keyword_only_argument(self):
        @dispatch_on('left', 'right')
        def render(left, *, right='text'):
            return 'default', left, right

        @render.register(int, str)
        def render_int_str(left, *, right):
            return 'int-str', left, right

        self.assertEqual(render(2, right='word'), ('int-str', 2, 'word'))
        self.assertEqual(render(left=2, right='word'), ('int-str', 2, 'word'))
        self.assertEqual(render(2), ('int-str', 2, 'text'))
        self.assertEqual(render(2, right=3), ('default', 2, 3))
        self.assertEqual(inspect.signature(render),
                         inspect.signature(render.default))

    def test_object_uses_default(self):
        @singledispatch
        def g(obj):
            return "base"

        self.assertEqual(g(object()), "base")

        @g.register(object)
        def g_object(obj):
            return "object"

        self.assertEqual(g(object()), "object")

    def test_object_uses_default_in_multiple_dispatch(self):
        @dispatch_on('left', 'right')
        def g(left, right):
            return "base"

        self.assertEqual(g(object(), 1), "base")
        self.assertEqual(g(1, object()), "base")
        self.assertEqual(g(object(), object()), "base")

    def test_object_with_virtual_ancestor_uses_default(self):
        # object() is Hashable, but object cannot be linearized before
        # Hashable: object instances must use the default implementation
        @singledispatch
        def g(obj):
            return "base"

        @g.register(c.Hashable)
        def g_hashable(obj):
            return "hashable"

        self.assertEqual(g(object()), "base")
        self.assertEqual(g(1), "hashable")
        self.assertEqual(g.dispatch_info(object), [])

        @dispatch_on('left', 'right')
        def h(left, right):
            return "base"

        @h.register(c.Hashable, int)
        def h_hashable_int(left, right):
            return "hashable, int"

        self.assertEqual(h(object(), 1), "base")
        self.assertEqual(h(1, object()), "base")
        self.assertEqual(h(object(), object()), "base")
        self.assertEqual(h(1, 1), "hashable, int")

    def test_virtual_ancestor_of_final_types(self):
        # see https://github.com/micheles/decorator/issues/198
        @singledispatch
        def g(obj):
            return "base"

        @g.register(c.Sequence)
        def g_sequence(obj):
            return "sequence"

        self.assertEqual(g([1, 2]), "sequence")
        self.assertEqual(g(range(3)), "sequence")
        self.assertEqual(g(memoryview(b"abc")), "sequence")
        self.assertEqual(g.dispatch_info(range)[:2],
                         [('range',), ('Sequence',)])

        class Color(enum.Enum):  # final, with a metaclass other than ABCMeta
            RED = 1

        @singledispatch
        def h(obj):
            return "base"

        @h.register(c.Hashable)
        def h_hashable(obj):
            return "hashable"

        for obj in (True, None, Ellipsis, NotImplemented, Color.RED):
            self.assertEqual(h(obj), "hashable")

    def test_virtual_ancestor_of_final_types_in_multiple_dispatch(self):
        @dispatch_on('left', 'right')
        def g(left, right):
            return "base"

        @g.register(c.Sequence, c.Sequence)
        def g_sequences(left, right):
            return "sequences"

        for left in (range(2), memoryview(b"ab")):
            for right in (range(2), memoryview(b"ab")):
                self.assertEqual(g(left, right), "sequences")
        self.assertEqual(g(range(2), 1), "base")

    def test_virtual_ancestor_without_subclassing(self):
        # computing the virtual MRO must not create subclasses of the type
        subclasses = []

        class Base(object):
            def __init_subclass__(cls, **kw):
                super().__init_subclass__(**kw)
                subclasses.append(cls)

            def __len__(self):  # implicitly a Sized
                return 0

        @singledispatch
        def g(obj):
            return "base"

        @g.register(c.Sized)
        def g_sized(obj):
            return "sized"

        self.assertEqual(g(Base()), "sized")
        self.assertEqual(subclasses, [])

    def test_class_arguments(self):
        # type(int) is type, and type.mro() is an unbound method
        @singledispatch
        def g(obj):
            return "base"

        @g.register(c.Sized)
        def g_sized(obj):
            return "sized"

        self.assertEqual(g(int), "base")
        self.assertEqual(g(list), "base")  # the class is not Sized
        self.assertEqual(g(c.Sized), "base")  # type is ABCMeta

    def test_simple_overloads(self):
        @singledispatch
        def g(obj):
            return "base"

        @g.register(int)
        def g_int(i):
            return "integer"

        self.assertEqual(g("str"), "base")
        self.assertEqual(g(1), "integer")
        self.assertEqual(g([1, 2, 3]), "base")

    def test_mro(self):
        @singledispatch
        def g(obj):
            return "base"

        class A(object):
            pass

        class C(A):
            pass

        class B(A):
            pass

        class D(C, B):
            pass

        @g.register(A)
        def g_A(a):
            return "A"

        @g.register(B)
        def g_B(b):
            return "B"

        self.assertEqual(g(A()), "A")
        self.assertEqual(g(B()), "B")
        self.assertEqual(g(C()), "A")
        self.assertEqual(g(D()), "B")

    def test_register_decorator(self):
        @singledispatch
        def g(obj):
            return "base"

        @g.register(int)
        def g_int(i):
            return "int %s" % (i,)
        self.assertEqual(g(""), "base")
        self.assertEqual(g(12), "int 12")

    def test_register_error(self):
        @singledispatch
        def g(obj):
            return "base"

        with assertRaises(TypeError):
            # wrong number of arguments
            @g.register(int)
            def g_int():
                return "int"

    def test_wrapping_attributes(self):
        @singledispatch
        def g(obj):
            "Simple test"
            return "Test"
        self.assertEqual(g.__name__, "g")
        if sys.flags.optimize < 2:
            self.assertEqual(g.__doc__, "Simple test")

    def test_c_classes(self):
        @singledispatch
        def g(obj):
            return "base"

        @g.register(decimal.DecimalException)
        def _(obj):
            return obj.args
        subn = decimal.Subnormal("Exponent < Emin")
        rnd = decimal.Rounded("Number got rounded")
        self.assertEqual(g(subn), ("Exponent < Emin",))
        self.assertEqual(g(rnd), ("Number got rounded",))

        @g.register(decimal.Subnormal)
        def _g(obj):
            return "Too small to care."
        self.assertEqual(g(subn), "Too small to care.")
        self.assertEqual(g(rnd), ("Number got rounded",))

    def test_register_abc(self):
        d = {"a": "b"}
        l = [1, 2, 3]
        s = set([object(), None])
        f = frozenset(s)
        t = (1, 2, 3)

        @singledispatch
        def g(obj):
            return "base"

        self.assertEqual(g(d), "base")
        self.assertEqual(g(l), "base")
        self.assertEqual(g(s), "base")
        self.assertEqual(g(f), "base")
        self.assertEqual(g(t), "base")

        g.register(c.Sized)(lambda obj: "sized")
        self.assertEqual(g(d), "sized")
        self.assertEqual(g(l), "sized")
        self.assertEqual(g(s), "sized")
        self.assertEqual(g(f), "sized")
        self.assertEqual(g(t), "sized")

        g.register(c.MutableMapping)(lambda obj: "mutablemapping")
        self.assertEqual(g(d), "mutablemapping")
        self.assertEqual(g(l), "sized")
        self.assertEqual(g(s), "sized")
        self.assertEqual(g(f), "sized")
        self.assertEqual(g(t), "sized")

        g.register(ChainMap)(lambda obj: "chainmap")
        # irrelevant ABCs registered
        self.assertEqual(g(d), "mutablemapping")
        self.assertEqual(g(l), "sized")
        self.assertEqual(g(s), "sized")
        self.assertEqual(g(f), "sized")
        self.assertEqual(g(t), "sized")

        g.register(c.MutableSequence)(lambda obj: "mutablesequence")
        self.assertEqual(g(d), "mutablemapping")
        self.assertEqual(g(l), "mutablesequence")
        self.assertEqual(g(s), "sized")
        self.assertEqual(g(f), "sized")
        self.assertEqual(g(t), "sized")

        g.register(c.MutableSet)(lambda obj: "mutableset")
        self.assertEqual(g(d), "mutablemapping")
        self.assertEqual(g(l), "mutablesequence")
        self.assertEqual(g(s), "mutableset")
        self.assertEqual(g(f), "sized")
        self.assertEqual(g(t), "sized")

        g.register(c.Mapping)(lambda obj: "mapping")
        self.assertEqual(g(d), "mutablemapping")  # not specific enough
        self.assertEqual(g(l), "mutablesequence")
        self.assertEqual(g(s), "mutableset")
        self.assertEqual(g(f), "sized")
        self.assertEqual(g(t), "sized")

        g.register(c.Sequence)(lambda obj: "sequence")
        self.assertEqual(g(d), "mutablemapping")
        self.assertEqual(g(l), "mutablesequence")
        self.assertEqual(g(s), "mutableset")
        self.assertEqual(g(f), "sized")
        self.assertEqual(g(t), "sequence")

        g.register(c.Set)(lambda obj: "set")
        self.assertEqual(g(d), "mutablemapping")
        self.assertEqual(g(l), "mutablesequence")
        self.assertEqual(g(s), "mutableset")
        self.assertEqual(g(f), "set")
        self.assertEqual(g(t), "sequence")

        g.register(dict)(lambda obj: "dict")
        self.assertEqual(g(d), "dict")
        self.assertEqual(g(l), "mutablesequence")
        self.assertEqual(g(s), "mutableset")
        self.assertEqual(g(f), "set")
        self.assertEqual(g(t), "sequence")

        g.register(list)(lambda obj: "list")
        self.assertEqual(g(d), "dict")
        self.assertEqual(g(l), "list")
        self.assertEqual(g(s), "mutableset")
        self.assertEqual(g(f), "set")
        self.assertEqual(g(t), "sequence")

        g.register(set)(lambda obj: "concrete-set")
        self.assertEqual(g(d), "dict")
        self.assertEqual(g(l), "list")
        self.assertEqual(g(s), "concrete-set")
        self.assertEqual(g(f), "set")
        self.assertEqual(g(t), "sequence")

        g.register(frozenset)(lambda obj: "frozen-set")
        self.assertEqual(g(d), "dict")
        self.assertEqual(g(l), "list")
        self.assertEqual(g(s), "concrete-set")
        self.assertEqual(g(f), "frozen-set")
        self.assertEqual(g(t), "sequence")

        g.register(tuple)(lambda obj: "tuple")
        self.assertEqual(g(d), "dict")
        self.assertEqual(g(l), "list")
        self.assertEqual(g(s), "concrete-set")
        self.assertEqual(g(f), "frozen-set")
        self.assertEqual(g(t), "tuple")

    def test_mro_conflicts(self):
        @singledispatch
        def g(obj):
            return "base"

        class O(c.Sized):
            def __len__(self):
                return 0
        o = O()
        self.assertEqual(g(o), "base")
        g.register(c.Iterable)(lambda arg: "iterable")
        g.register(c.Container)(lambda arg: "container")
        g.register(c.Sized)(lambda arg: "sized")
        g.register(c.Set)(lambda arg: "set")
        self.assertEqual(g(o), "sized")
        c.Iterable.register(O)
        self.assertEqual(g(o), "sized")
        c.Container.register(O)
        with assertRaises(RuntimeError):  # was "sized" because in mro
            self.assertEqual(g(o), "sized")
        c.Set.register(O)
        self.assertEqual(g(o), "set")

        class P(object):
            pass
        p = P()
        self.assertEqual(g(p), "base")
        c.Iterable.register(P)
        self.assertEqual(g(p), "iterable")
        c.Container.register(P)

        with assertRaises(RuntimeError):
            self.assertEqual(g(p), "iterable")

        class Q(c.Sized):
            def __len__(self):
                return 0
        q = Q()
        self.assertEqual(g(q), "sized")
        c.Iterable.register(Q)
        self.assertEqual(g(q), "sized")
        c.Set.register(Q)
        self.assertEqual(g(q), "set")
        # because c.Set is a subclass of c.Sized and c.Iterable

        @singledispatch
        def h(obj):
            return "base"

        @h.register(c.Sized)
        def h_sized(arg):
            return "sized"

        @h.register(c.Container)
        def h_container(arg):
            return "container"
        # Even though Sized and Container are explicit bases of MutableMapping,
        # this ABC is implicitly registered on defaultdict which makes all of
        # MutableMapping's bases implicit as well from defaultdict's
        # perspective.
        with assertRaises(RuntimeError):
            self.assertEqual(h(defaultdict(lambda: 0)), "sized")

        class R(defaultdict):
            pass
        c.MutableSequence.register(R)

        @singledispatch
        def i(obj):
            return "base"

        @i.register(c.MutableMapping)
        def i_mapping(arg):
            return "mapping"

        @i.register(c.MutableSequence)
        def i_sequence(arg):
            return "sequence"
        r = R()
        with assertRaises(RuntimeError):  # was no error
            self.assertEqual(i(r), "sequence")

        class S(object):
            pass

        class T(S, c.Sized):
            def __len__(self):
                return 0
        t = T()
        self.assertEqual(h(t), "sized")
        c.Container.register(T)
        self.assertEqual(h(t), "sized")   # because it's explicitly in the MRO

        class U(object):
            def __len__(self):
                return 0
        u = U()
        self.assertEqual(h(u), "sized")
        # implicit Sized subclass inferred
        # from the existence of __len__()

        c.Container.register(U)
        # There is no preference for registered versus inferred ABCs.
        with assertRaises(RuntimeError):
            h(u)


@decorator
def partial_before_after(func, *args, **kwargs):
    return "<before>" + func(*args, **kwargs) + "<after>"


class PartialTestCase(unittest.TestCase):
    def test_before_after(self):
        def origin_func(x, y):
            return x + y
        _func = functools.partial(origin_func, "x")
        partial_func = partial_before_after(_func)
        out = partial_func("y")
        self.assertEqual(out, '<before>xy<after>')

    def test_decorating_partial_does_not_change_its_signature(self):
        def origin_func(x, y):
            return x + y
        original = functools.partial(origin_func, "x")
        original.custom = "preserved"
        signature = inspect.signature(original)

        first = partial_before_after(original)
        self.assertEqual(inspect.signature(original), signature)
        self.assertFalse(hasattr(original, '__wrapped__'))
        self.assertEqual(first.custom, "preserved")

        second = partial_before_after(original)
        self.assertEqual(inspect.signature(first), signature)
        self.assertEqual(inspect.signature(second), signature)
        self.assertEqual(first("y"), '<before>xy<after>')
        self.assertEqual(second("z"), '<before>xz<after>')

    def test_partial_of_decorated_function_keeps_bound_signature(self):
        @partial_before_after
        def origin_func(x, y):
            return x + y

        original = functools.partial(origin_func, "x")
        signature = inspect.signature(original)
        wrapped = partial_before_after(original)

        self.assertEqual(tuple(signature.parameters), ('y',))
        self.assertEqual(inspect.signature(wrapped), signature)
        self.assertEqual(inspect.signature(wrapped.__wrapped__), signature)
        self.assertEqual(inspect.signature(original), signature)
        self.assertEqual(wrapped("y"), '<before><before>xy<after><after>')


class FunctionMakerAnnotationsTestCase(unittest.TestCase):
    @staticmethod
    def identity(func, *args, **kwargs):
        return func(*args, **kwargs)

    def test_concrete_annotations_are_preserved(self):
        def original(value: int) -> str:
            return str(value)

        wrapped = decoratorx(self.identity)(original)
        self.assertEqual(wrapped(3), '3')
        self.assertEqual(wrapped.__annotations__, original.__annotations__)

    def test_string_annotations_are_preserved(self):
        namespace = {}
        exec('from __future__ import annotations\n'
             'def original(value: Undefined) -> Undefined: return value', namespace)
        original = namespace['original']
        wrapped = decoratorx(self.identity)(original)
        self.assertEqual(wrapped(3), 3)
        self.assertEqual(wrapped.__annotations__, original.__annotations__)
        self.assertEqual(wrapped.__annotations__,
                         {'value': 'Undefined', 'return': 'Undefined'})

    @unittest.skipIf(PYVER < (3, 14), 'requires deferred annotations')
    def test_failing_annotations_are_not_lost(self):
        import annotationlib

        namespace = {}
        exec('import types\n'
             'def original(value: types.NotThere) -> int: return value', namespace)
        wrapped = decoratorx(self.identity)(namespace['original'])
        self.assertEqual(wrapped(3), 3)
        self.assertEqual(annotationlib.get_annotations(
            wrapped, format=annotationlib.Format.STRING),
            {'value': 'types.NotThere', 'return': 'int'})

    @unittest.skipIf(PYVER < (3, 14), 'requires deferred annotations')
    def test_type_checking_only_annotations_do_not_prevent_decoration(self):
        import annotationlib

        namespace = {}
        exec('from typing import TYPE_CHECKING\n'
             'if TYPE_CHECKING:\n'
             '    from collections.abc import Sequence\n'
             'def original(values: Sequence[int], *, factor: int = 2) -> int:\n'
             '    return len(values) * factor', namespace)
        original = namespace['original']
        wrapped = decoratorx(self.identity)(original)
        self.assertEqual(wrapped([1, 2], factor=3), 6)
        self.assertEqual(wrapped.__code__.co_argcount, 1)
        self.assertEqual(wrapped.__code__.co_kwonlyargcount, 1)
        self.assertEqual(wrapped.__kwdefaults__, {'factor': 2})
        annotations = annotationlib.get_annotations(
            wrapped, format=annotationlib.Format.FORWARDREF)
        self.assertIsInstance(annotations['values'], annotationlib.ForwardRef)
        original_annotations = annotationlib.get_annotations(
            original, format=annotationlib.Format.FORWARDREF)
        self.assertEqual(annotations['values'].__forward_arg__,
                         original_annotations['values'].__forward_arg__)
        namespace['Sequence'] = c.Sequence
        self.assertEqual(wrapped.__annotations__['values'], c.Sequence[int])
        self.assertIs(annotations['return'], int)

    @unittest.skipIf(PYVER < (3, 14), 'requires deferred annotations')
    def test_annotations_resolve_after_a_later_definition(self):
        namespace = {}
        exec('def original(value: Later) -> Later: return value', namespace)
        original = namespace['original']
        wrapped = decoratorx(self.identity)(original)
        second = decoratorx(self.identity)(wrapped)
        self.assertEqual(second(3), 3)
        with self.assertRaises(NameError):
            second.__annotations__
        namespace['Later'] = int
        expected = {'value': int, 'return': int}
        self.assertEqual(second.__annotations__, expected)
        self.assertEqual(wrapped.__annotations__, expected)
        self.assertEqual(original.__annotations__, expected)

    @unittest.skipIf(PYVER < (3, 14), 'requires deferred annotations')
    def test_annotations_keep_the_original_closure(self):
        namespace = {}
        exec('def factory():\n'
             '    class Local: pass\n'
             '    def original(value: Local, other: Later) -> Local:\n'
             '        return value\n'
             '    return original, Local\n'
             'original, Local = factory()', namespace)
        original = namespace['original']
        generated = FunctionMaker.create(
            original, 'return target(value, other)', {'target': original})
        namespace['Later'] = str
        local = namespace['Local']
        value = local()
        self.assertIs(generated(value, 'text'), value)
        self.assertEqual(generated.__annotations__,
                         {'value': local, 'other': str, 'return': local})

    @unittest.skipIf(PYVER < (3, 14), 'requires deferred annotations')
    def test_async_wrapper_keeps_deferred_annotations(self):
        async def caller(func, *args, **kwargs):
            return await func(*args, **kwargs)

        namespace = {}
        exec('async def original(value: Later) -> Later: return value', namespace)
        wrapped = decoratorx(caller)(namespace['original'])
        self.assertTrue(inspect.iscoroutinefunction(wrapped))
        self.assertEqual(asyncio.run(wrapped(3)), 3)
        namespace['Later'] = int
        self.assertEqual(wrapped.__annotations__, {'value': int, 'return': int})


if PYVER >= (3, 14):
    # testing forward references in python 3.14+, see
    # https://github.com/micheles/decorator/issues/177#issuecomment-4471451108
    @decorator
    def identity(func, *args, **kwargs):
        return func(*args, **kwargs)

    @identity
    def foo(ints: Sequence[int]) -> None:
        pass


if __name__ == '__main__':
    unittest.main()
