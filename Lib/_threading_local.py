"""Thread-local objects.

(Note that this module provides a Python version of the threading.local
 class.  Depending on the version of Python you're using, there may be a
 faster one available.  You should always import the `local` class from
 `threading`.)

Thread-local objects support the management of thread-local data.
If you have data that you want to be local to a thread, simply create
a thread-local object and use its attributes:

  >>> mydata = local()
  >>> mydata.number = 42
  >>> mydata.number
  42

You can also access the local-object's dictionary:

  >>> mydata.__dict__
  {'number': 42}
  >>> mydata.__dict__.setdefault('widgets', [])
  []
  >>> mydata.widgets
  []

What's important about thread-local objects is that their data are
local to a thread. If we access the data in a different thread:

  >>> log = []
  >>> def f():
  ...     items = sorted(mydata.__dict__.items())
  ...     log.append(items)
  ...     mydata.number = 11
  ...     log.append(mydata.number)

  >>> import threading
  >>> thread = threading.Thread(target=f)
  >>> thread.start()
  >>> thread.join()
  >>> log
  [[], 11]

we get different data.  Furthermore, changes made in the other thread
don't affect data seen in this thread:

  >>> mydata.number
  42

Of course, values you get from a local object, including a __dict__
attribute, are for whatever thread was current at the time the
attribute was read.  For that reason, you generally don't want to save
these values across threads, as they apply only to the thread they
came from.

You can create custom local objects by subclassing the local class:

  >>> class MyLocal(local):
  ...     number = 2
  ...     def __init__(self, /, **kw):
  ...         self.__dict__.update(kw)
  ...     def squared(self):
  ...         return self.number ** 2

This can be useful to support default values, methods and
initialization.  Note that if you define an __init__ method, it will be
called each time the local object is used in a separate thread.  This
is necessary to initialize each thread's dictionary.

Now if we create a local object:

  >>> mydata = MyLocal(color='red')

Now we have a default number:

  >>> mydata.number
  2

an initial color:

  >>> mydata.color
  'red'
  >>> del mydata.color

And a method that operates on the data:

  >>> mydata.squared()
  4

As before, we can access the data in a separate thread:

  >>> log = []
  >>> thread = threading.Thread(target=f)
  >>> thread.start()
  >>> thread.join()
  >>> log
  [[('color', 'red')], 11]

without affecting this thread's data:

  >>> mydata.number
  2
  >>> mydata.color
  Traceback (most recent call last):
  ...
  AttributeError: 'MyLocal' object has no attribute 'color'

Note that subclasses can define slots, but they are not thread
local. They are shared across threads:

  >>> class MyLocal(local):
  ...     __slots__ = 'number'

  >>> mydata = MyLocal()
  >>> mydata.number = 42
  >>> mydata.color = 'red'

So, the separate thread:

  >>> thread = threading.Thread(target=f)
  >>> thread.start()
  >>> thread.join()

affects what we see:

  >>> mydata.number
  11

>>> del mydata
"""

from weakref import ref
from contextlib import contextmanager

__all__ = ["local"]

# We need to use objects from the threading module, but the threading
# module may also want to use our `local` class, if support for locals
# isn't compiled in to the `thread` module.  This creates potential problems
# with circular imports.  For that reason, we don't import `threading`
# until the bottom of this file (a hack sufficient to worm around the
# potential problems).  Note that all platforms on CPython do have support
# for locals in the `thread` module, and there is no circular import problem
# then, so problems introduced by fiddling the order of imports here won't
# manifest.

class _localimpl:
    """A class managing thread-local dicts"""
    __slots__ = 'key', 'dicts', 'localargs', 'locallock', '__weakref__'

    def __init__(self):
        # The key used in the Thread objects' attribute dicts.
        # We keep it a string for speed but make it unlikely to clash with
        # a "real" attribute.
        # 每个 local 实例唯一的字符串键，插入线程对象的 __dict__，用于定位 weakref。
        self.key = '_threading_local._localimpl.' + str(id(self))
        # { id(Thread) -> (ref(Thread), thread-local dict) }
        # 以线程 id 为键，值为（线程弱引用, 线程专属属性字典）
        self.dicts = {}

    def get_dict(self):
        """Return the dict for the current thread. Raises KeyError if none
        defined."""
        # 获取当前线程的专属属性字典。
        thread = current_thread()
        return self.dicts[id(thread)][1]

    def create_dict(self):
        """Create a new dict for the current thread, and return it."""
        # 为当前线程分配一个新的属性字典。
        # 建立双向弱引用关系，实现资源自动回收，防止内存泄漏。
        # 使用 weakref（弱引用）指向线程对象和 _localimpl，
        # 当线程对象或者 _localimpl 被外部彻底移除（即没有其他强引用）后，弱引用感知到对象消亡，会自动触发回调（如 local_deleted、thread_deleted），
        # 把相关数据从 dicts 或线程对象的 __dict__ 里清理掉。
        localdict = {}
        key = self.key
        thread = current_thread()
        idt = id(thread)
        def local_deleted(_, key=key):
            # When the localimpl is deleted, remove the thread attribute.
            # 当 localimpl 被删除时，移除线程对象的对应属性。
            thread = wrthread()
            if thread is not None:
                del thread.__dict__[key]
        def thread_deleted(_, idt=idt):
            # When the thread is deleted, remove the local dict.
            # Note that this is suboptimal if the thread object gets
            # caught in a reference loop. We would like to be called
            # as soon as the OS-level thread ends instead.
            # 当线程对象被删除时，移除 localimpl 的 dicts 对应项。
            local = wrlocal()
            if local is not None:
                dct = local.dicts.pop(idt)
        # localimpl 的弱引用
        wrlocal = ref(self, local_deleted)
        # 线程对象的弱引用
        wrthread = ref(thread, thread_deleted)
        # 在线程对象上挂弱引用指针回 localimpl
        thread.__dict__[key] = wrlocal
        # 保存线程专属属性字典
        self.dicts[idt] = wrthread, localdict
        return localdict


@contextmanager
def _patch(self):
    # 临时把 local 实例的 __dict__ 替换成当前线程自己的属性字典，实现“访问线程专属数据”的效果。
    # 先拿到 local 实例的实现对象 impl。
    impl = object.__getattribute__(self, '_local__impl')
    try:
        # 获取当前线程专属的属性字典。
        dct = impl.get_dict()
    except KeyError:
        dct = impl.create_dict()
        args, kw = impl.localargs
        self.__init__(*args, **kw)
    # 用锁保护 __dict__ 的替换，防止并发问题。
    with impl.locallock:
        # 将 local 实例的 __dict__ 指向当前线程的属性字典。
        object.__setattr__(self, '__dict__', dct)
        yield
        # yield 后，外部对 local 的属性访问、赋值、删除，都会作用在这个线程自己的属性字典上。


# wrm: TSL入口
# local 实例
#  └─ _local__impl (实现对象)
#       └─ dicts: {
#              线程A id: (A弱引用, {A的属性字典}),
#              线程B id: (B弱引用, {B的属性字典}),
#              ...
#          }
class local:
    # __slots__ 限定了实例可以拥有的属性为 _local__impl 和 __dict__，减少内存占用，提高属性访问速度。
    # __dict__ 是为了兼容属性字典。
    __slots__ = '_local__impl', '__dict__'

    # __new__ 是对象创建方法，比 __init__ 先调用
    def __new__(cls, /, *args, **kw):
        # 只允许在自定义 __init__ 时传参数，否则报错。
        if (args or kw) and (cls.__init__ is object.__init__):
            raise TypeError("Initialization arguments are not supported")
        # 创建一个新的类实例 self。
        self = object.__new__(cls)
        # 创建 _localimpl() 实例，这个对象用于维护每个线程自己的数据（内部细节见 _localimpl）。
        impl = _localimpl()
        # impl.localargs 保存初始化参数，impl.locallock 是线程锁，保证并发安全。
        impl.localargs = (args, kw)
        impl.locallock = RLock()
        # 把 impl 这个实现对象存到 self._local__impl 属性中。
        object.__setattr__(self, '_local__impl', impl)
        # We need to create the thread dict in anticipation of
        # __init__ being called, to make sure we don't call it
        # again ourselves.
        # 调用 impl.create_dict()，为当前线程提前创建一个属性字典，确保后续 __init__ 不会重复初始化。
        impl.create_dict()
        return self

    # 当访问实例属性时调用。
    # 进入 _patch(self) 上下文管理器，这一步会替换 self 的 __dict__ 成当前线程专属的属性字典（核心机制）。
    # 这样，每个线程访问 local 实例时，看到的 __dict__ 都是属于自己的。
    # 完成属性的安全获取。
    def __getattribute__(self, name):
        with _patch(self):
            return object.__getattribute__(self, name)

    def __setattr__(self, name, value):
        # 禁止直接修改 __dict__ 属性（只读），防止破坏隔离机制。
        if name == '__dict__':
            raise AttributeError(
                "%r object attribute '__dict__' is read-only"
                % self.__class__.__name__)
        # 进入 _patch(self)，保证操作的是当前线程专属的属性字典。
        with _patch(self):
            # 安全设置属性值。
            return object.__setattr__(self, name, value)

    def __delattr__(self, name):
        # 同理，禁止删除 __dict__。
        if name == '__dict__':
            raise AttributeError(
                "%r object attribute '__dict__' is read-only"
                % self.__class__.__name__)
        with _patch(self):
            # 进入 _patch(self)，安全删除属于当前线程的数据。
            return object.__delattr__(self, name)


from threading import current_thread, RLock
