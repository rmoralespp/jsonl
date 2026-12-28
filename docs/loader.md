# jsonl.loader

Low-level generator that deserializes a line stream into Python objects.
This is the building block used internally by `jsonl.load`. Before parsing, each line is
normalized: a leading UTF-8 BOM is stripped from the first line, and a single leading record
separator (`0x1E`) is tolerated at the start of any line.

## Function Signature

```python
jsonl.loader(stream, broken, *, cls=None, skip_empty=False, on_error=None, **kwargs)
```

### Parameters

| Parameter  | Type                                             | Default            | Description                                                       |
|------------|--------------------------------------------------|--------------------|-------------------------------------------------------------------|
| `stream`   | iterable of `str` or `bytes`                     | *(required)*       | Any iterable yielding one JSON line per iteration                 |
| `broken`   | `bool`                                           | *(required)*       | If `True`, skip malformed lines and log a warning                 |
| `cls`      | `type[json.JSONDecoder]` or `Callable` or `None` | `json.JSONDecoder` | Custom decoder                                                    |
| `skip_empty` | `bool`                                         | `False`            | If `True`, skip empty lines and lines containing only ASCII whitespace instead of treating them as broken lines |
| `on_error` | `Callable` or `None`                             | `None`             | Callback invoked with a `RecordError` for each malformed line; in strict mode, it runs before the `RecordError` is raised |
| `**kwargs` |                                                  |                    | Keyword arguments passed to the Custom decoder (`cls`)            |

### Returns

`Iterator[Any]` — An iterator yielding deserialized Python objects, one per line.

---

## Examples

### Deserialize from an in-memory list

```python
import jsonl

lines = ['{"name": "Alice"}\n', '{"name": "Bob"}\n']

for item in jsonl.loader(lines, False):
    print(item)
```

*Output:*

```text
{'name': 'Alice'}
{'name': 'Bob'}
```

### Deserialize bytes lines

```python
import jsonl

lines = [b'{"x": 1}\n', b'{"x": 2}\n']

for item in jsonl.loader(lines, False):
    print(item)
```

### Skip malformed lines

```python
import jsonl

lines = ['{"valid": true}\n', 'not json\n', '{"also": "valid"}\n']

for item in jsonl.loader(lines, True):
    print(item)
```

*Output:*

```text
{'valid': True}
{'also': 'valid'}
```

### With a custom decoder

```python
import orjson
import jsonl

lines = [b'{"name": "Alice"}\n', b'{"name": "Bob"}\n']

for item in jsonl.loader(lines, False, cls=orjson.loads):
    print(item)
```
