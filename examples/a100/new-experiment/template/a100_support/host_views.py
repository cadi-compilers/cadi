"""Pack host array views, preserving aliasing and BF16 round-to-nearest-even."""
import ctypes
import numpy as np


def dtype_name(dtype):
    if hasattr(dtype, 'name'):
        name = dtype.name
    else:
        try:
            name = np.dtype(dtype).name
        except TypeError:
            name = str(dtype).rsplit('.', 1)[-1]
    return {'bf16': 'bfloat16', 'fp16': 'float16', 'fp32': 'float32',
            'fp64': 'float64'}.get(name, name)


def byte_bounds(array):
    function = getattr(np, 'byte_bounds', None)
    if function is None:
        function = np.lib.array_utils.byte_bounds
    return function(array)


class HostView:
    def __init__(self, array, dtype, host_dtype, owners=()):
        self.array = array
        self.dtype = dtype if dtype == 'bfloat16' else np.dtype(dtype)
        self.host_dtype = np.dtype(host_dtype)
        self.shape = array.shape
        self.owners = owners

    def data_ptr(self):
        return self.array.ctypes.data


def upload_aliased(arrays, pointer_dtypes):
    targets = {name: dtype_name(pointer_dtypes.get(name, array.dtype)) for name, array in arrays.items()}
    convert = any(targets[name] == 'bfloat16' and array.dtype != np.uint16
                  for name, array in arrays.items())
    if not convert:
        result = {}
        for name, array in arrays.items():
            target = targets[name]
            storage = np.dtype('uint16') if target == 'bfloat16' else np.dtype(target)
            if array.dtype != storage:
                if len(arrays) != 1:
                    raise ValueError('mixed-width aliased conversion needs an explicit layout contract')
                array = array.astype(storage)
            result[name] = HostView(array, target, arrays[name].dtype, tuple(arrays.values()))
        return result
    if any(array.dtype != np.float32 or targets[name] != 'bfloat16' for name, array in arrays.items()):
        raise ValueError('aliased BF16 value buffers must share a float32 host representation')
    bounds = [byte_bounds(array) for array in arrays.values()]
    low = min(a for a, b in bounds)
    high = max(b for a, b in bounds)
    if low == high:
        raw = np.empty(0, dtype=np.uint16)
    else:
        backing = (ctypes.c_char * (high-low)).from_address(low)
        values = np.frombuffer(backing, dtype=np.float32)
        bits = values.view(np.uint32)
        rounded = bits + np.uint32(0x7fff) + ((bits >> 16) & 1)
        rounded = np.where(np.isnan(values), bits | np.uint32(0x00400000), rounded)
        raw = (rounded >> 16).astype(np.uint16)
    result = {}
    for name, array in arrays.items():
        if (array.ctypes.data-low) % 4 or any(stride % 4 for stride in array.strides):
            raise ValueError('unaligned BF16 host view')
        view = np.ndarray(array.shape, dtype=np.uint16, buffer=raw,
                          offset=(array.ctypes.data-low)//2,
                          strides=tuple(stride//2 for stride in array.strides))
        result[name] = HostView(view, 'bfloat16', array.dtype, (raw, *arrays.values()))
    return result
