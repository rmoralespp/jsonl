# -*- coding: utf-8 -*-
import json
import pickle

import pytest

import jsonl
import tests


def test_empty():
    assert list(jsonl.loads("")) == []


def test_basic():
    result = list(jsonl.loads(tests.string_data))
    assert result == tests.data


def test_roundtrip():
    text = jsonl.dumps(tests.data)
    result = list(jsonl.loads(text))
    assert result == tests.data


def test_returns_iterator():
    result = jsonl.loads(tests.string_data)
    assert hasattr(result, "__next__")


def test_broken_skip():
    text = '{"a": 1}\ninvalid\n{"b": 2}\n'
    result = list(jsonl.loads(text, broken=True))
    assert result == [{"a": 1}, {"b": 2}]


def test_broken_raise():
    text = '{"a": 1}\ninvalid\n{"b": 2}\n'
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads(text, broken=False))


def test_custom_decoder_cls():
    result = list(jsonl.loads(tests.string_data, cls=json.JSONDecoder))
    assert result == tests.data


def test_whitespace_around_json():
    text = '  {"a": 1}  \n\t{"b": 2}\t\n'
    result = list(jsonl.loads(text))
    assert result == [{"a": 1}, {"b": 2}]


def test_whitespace_only_line_raises():
    text = '{"a": 1}\n  \n{"b": 2}\n'
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads(text, broken=False))


def test_whitespace_only_line_skipped_when_broken():
    text = '{"a": 1}\n  \n{"b": 2}\n'
    result = list(jsonl.loads(text, broken=True))
    assert result == [{"a": 1}, {"b": 2}]


def test_bom_is_stripped():
    text = "\ufeff{\"a\": 1}\n{\"b\": 2}\n"
    result = list(jsonl.loads(text))
    assert result == [{"a": 1}, {"b": 2}]


def test_bom_only_stripped_on_first_line():
    text = '{"a": 1}\n\ufeff{"b": 2}\n'
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads(text))


def test_record_separator_is_skipped():
    text = '\x1e{"a": 1}\n\x1e{"b": 2}\n'
    result = list(jsonl.loads(text))
    assert result == [{"a": 1}, {"b": 2}]


def test_record_separator_after_bom_is_skipped():
    text = '\ufeff\x1e{"a": 1}\n'
    result = list(jsonl.loads(text))
    assert result == [{"a": 1}]


def test_record_separator_skips_at_most_one():
    text = '\x1e\x1e{"a": 1}\n'
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads(text))


def test_record_separator_invalid_after_prefix_raises():
    text = "\x1einvalid\n"
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads(text))


def test_record_separator_invalid_after_prefix_skipped_when_broken():
    text = '\x1e{"a": 1}\n\x1einvalid\n{"b": 2}\n'
    result = list(jsonl.loads(text, broken=True))
    assert result == [{"a": 1}, {"b": 2}]


def test_skip_empty_disabled_by_default():
    text = '{"a": 1}\n\n{"b": 2}\n'
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads(text))


def test_skip_empty():
    text = '\n{"a": 1}\n\n   \n{"b": 2}\n\n'
    result = list(jsonl.loads(text, skip_empty=True))
    assert result == [{"a": 1}, {"b": 2}]


def test_skip_empty_crlf_blank_line():
    text = '{"a": 1}\r\n\r\n{"b": 2}\r\n'
    result = list(jsonl.loads(text, skip_empty=True))
    assert result == [{"a": 1}, {"b": 2}]


def test_skip_empty_record_separator_only_line():
    text = '{"a": 1}\n\x1e\n{"b": 2}\n'
    result = list(jsonl.loads(text, skip_empty=True))
    assert result == [{"a": 1}, {"b": 2}]


def test_skip_empty_unicode_whitespace_is_not_blank():
    # Only ASCII whitespace counts as blank: a non-breaking space line stays a broken line.
    text = '{"a": 1}\n\xa0\n{"b": 2}\n'
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads(text, skip_empty=True))


def test_record_error_context_in_strict_mode():
    text = '{"a": 1}\ninvalid\n{"b": 2}\n'
    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.loads(text))
    error = excinfo.value
    assert isinstance(error, ValueError)  # RecordError is a ValueError subclass
    assert error.line_number == 2
    assert error.raw_line == "invalid"
    assert error.source is None
    assert error.member is None
    assert isinstance(error.original, jsonl.RecordDecodeError)
    assert isinstance(error.original.__cause__, json.JSONDecodeError)
    assert error.__cause__ is error.original


def test_record_error_raw_line_after_prefix_stripping():
    # raw_line is the line as decoded: BOM and record separator already stripped.
    text = "\ufeff\x1e{\"a\": 1}\n\x1einvalid\n"
    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.loads(text))
    assert excinfo.value.line_number == 2
    assert excinfo.value.raw_line == "invalid"


def test_record_error_line_number_counts_skipped_empty_lines():
    text = '{"a": 1}\n\n\ninvalid\n'
    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.loads(text, skip_empty=True))
    assert excinfo.value.line_number == 4


def test_on_error_collects_every_broken_line():
    errors = []
    text = 'bad1\n{"a": 1}\nbad2\n{"b": 2}\nbad3\n'
    result = list(jsonl.loads(text, broken=True, on_error=errors.append))
    assert result == [{"a": 1}, {"b": 2}]
    assert [(error.line_number, error.raw_line) for error in errors] == [
        (1, "bad1"),
        (3, "bad2"),
        (5, "bad3"),
    ]
    assert all(isinstance(error, jsonl.RecordError) for error in errors)
    assert all(error.source is None and error.member is None for error in errors)


def test_on_error_is_called_before_raising_in_strict_mode():
    errors = []
    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.loads('bad\n{"a": 1}\n', on_error=errors.append))
    assert errors == [excinfo.value]


def test_on_error_callback_exception_propagates_and_aborts():
    def callback(error):
        raise RuntimeError("callback failed")

    records = []

    def consume():
        for item in jsonl.loads('{"a": 1}\nbad\n{"b": 2}\n', broken=True, on_error=callback):
            records.append(item)

    with pytest.raises(RuntimeError, match="callback failed"):
        consume()
    assert records == [{"a": 1}]


def test_broken_custom_decoder_failure_propagates():
    def decoder(line):
        raise RuntimeError("decoder implementation failed")

    errors = []
    with pytest.raises(RuntimeError, match="decoder implementation failed"):
        tests.consume(jsonl.loads('{"a": 1}\n', broken=True, cls=decoder, on_error=errors.append))
    assert errors == []


def test_strict_custom_decoder_failure_is_not_wrapped():
    def decoder(line):
        raise RuntimeError("decoder implementation failed")

    with pytest.raises(RuntimeError, match="decoder implementation failed") as excinfo:
        tests.consume(jsonl.loads('{"a": 1}\n', cls=decoder))
    assert not isinstance(excinfo.value, jsonl.RecordError)


def test_broken_custom_decoder_decode_error_propagates():
    # Only the built-in decoder is translated: a decoder passed via `cls`
    # raising even a json.JSONDecodeError propagates untouched instead of
    # being classified as a broken line.
    def decoder(line):
        if line.strip() == "bad":
            raise json.JSONDecodeError("Expecting value", line, 0)
        return json.loads(line)

    errors = []
    with pytest.raises(json.JSONDecodeError, match="Expecting value"):
        tests.consume(jsonl.loads('{"a": 1}\nbad\n{"b": 2}\n', broken=True, cls=decoder, on_error=errors.append))
    assert errors == []


def test_custom_decoder_value_error_propagates_even_when_broken():
    def decoder(line):
        raise ValueError("internal decoder bug")

    errors = []
    with pytest.raises(ValueError, match="internal decoder bug") as excinfo:
        tests.consume(jsonl.loads('{"a": 1}\n', broken=True, cls=decoder, on_error=errors.append))
    assert not isinstance(excinfo.value, jsonl.RecordError)
    assert errors == []


def test_custom_decoder_record_decode_error_is_recovered():
    def decoder(line):
        if line.strip() == "bad":
            raise jsonl.RecordDecodeError("invalid record")
        return json.loads(line)

    errors = []
    result = list(jsonl.loads('{"a": 1}\nbad\n{"b": 2}\n', broken=True, cls=decoder, on_error=errors.append))
    assert result == [{"a": 1}, {"b": 2}]
    assert len(errors) == 1
    assert isinstance(errors[0], jsonl.RecordError)
    assert isinstance(errors[0].original, jsonl.RecordDecodeError)
    assert errors[0].line_number == 2


def test_custom_decoder_record_decode_error_is_wrapped_in_strict_mode():
    def decoder(line):
        raise jsonl.RecordDecodeError("invalid record")

    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.loads('{"a": 1}\n', cls=decoder))
    assert isinstance(excinfo.value.original, jsonl.RecordDecodeError)


def test_json_decode_error_is_translated_to_record_decode_error():
    errors = []
    result = list(jsonl.loads('bad\n', broken=True, on_error=errors.append))
    assert result == []
    assert isinstance(errors[0].original, jsonl.RecordDecodeError)
    assert isinstance(errors[0].original.__cause__, json.JSONDecodeError)


def test_custom_decoder_unicode_decode_error_propagates():
    def decoder(line):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "internal decoder bug")

    errors = []
    with pytest.raises(UnicodeDecodeError, match="internal decoder bug"):
        tests.consume(jsonl.loads('{"a": 1}\n', broken=True, cls=decoder, on_error=errors.append))
    assert errors == []


def test_msgspec_decode_error_propagates_instead_of_being_translated():
    # msgspec is an optional dependency: a faithful stand-in exception carrying
    # its real module and class name. Decoders passed via `cls` are not
    # translated, so its native decode error propagates untouched.
    msgspec_decode_error = type("DecodeError", (ValueError,), {"__module__": "msgspec"})

    def decoder(line):
        if line.strip() == "bad":
            raise msgspec_decode_error("invalid record")
        return json.loads(line)

    errors = []
    with pytest.raises(msgspec_decode_error, match="invalid record") as excinfo:
        tests.consume(jsonl.loads('{"a": 1}\nbad\n{"b": 2}\n', broken=True, cls=decoder, on_error=errors.append))
    assert not isinstance(excinfo.value, jsonl.RecordError)
    assert errors == []


def test_rapidjson_decode_error_propagates_instead_of_being_translated():
    # python-rapidjson is an optional dependency: a faithful stand-in exception
    # carrying its real module and class name. Decoders passed via `cls` are
    # not translated, so its native decode error propagates untouched.
    rapidjson_decode_error = type("JSONDecodeError", (ValueError,), {"__module__": "rapidjson"})

    def decoder(line):
        if line.strip() == "bad":
            raise rapidjson_decode_error("invalid record")
        return json.loads(line)

    errors = []
    with pytest.raises(rapidjson_decode_error, match="invalid record") as excinfo:
        tests.consume(jsonl.loads('{"a": 1}\nbad\n{"b": 2}\n', broken=True, cls=decoder, on_error=errors.append))
    assert not isinstance(excinfo.value, jsonl.RecordError)
    assert errors == []


@pytest.mark.parametrize("decoder_cls", [json.JSONDecoder, type("SubDecoder", (json.JSONDecoder,), {})])
def test_json_decoder_cls_errors_are_recovered_when_broken(decoder_cls):
    errors = []
    result = list(jsonl.loads('bad\n{"a": 1}\n', broken=True, cls=decoder_cls, on_error=errors.append))
    assert result == [{"a": 1}]
    assert isinstance(errors[0].original, jsonl.RecordDecodeError)
    assert isinstance(errors[0].original.__cause__, json.JSONDecodeError)


def test_json_decoder_cls_errors_are_wrapped_in_strict_mode():
    with pytest.raises(jsonl.RecordError):
        tests.consume(jsonl.loads("bad\n", cls=json.JSONDecoder))


def test_deeply_nested_line_is_a_broken_line(monkeypatch):
    # Python 3.14+ bounds C recursion by the real stack size, so no fixed depth fails on every platform.
    def decode(text):
        if text.startswith("[["):
            raise RecursionError("maximum recursion depth exceeded")
        return json.loads(text)

    monkeypatch.setattr(jsonl, "_default_decode", decode)
    errors = []
    assert list(jsonl.loads("[1]\n[[]]\n[2]\n", broken=True, on_error=errors.append)) == [[1], [2]]
    assert [error.line_number for error in errors] == [2]
    assert isinstance(errors[0].original.__cause__, RecursionError)


def test_object_hook_errors_propagate_with_broken():
    def hook(obj):
        raise KeyError("missing")

    with pytest.raises(KeyError):
        tests.consume(jsonl.loads('{"a": 1}\n', broken=True, object_hook=hook))


def test_record_error_is_picklable():
    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.loads('{"a": 1}\nbad\n'))
    error = pickle.loads(pickle.dumps(excinfo.value))
    assert type(error) is jsonl.RecordError
    assert str(error) == str(excinfo.value)
    assert (error.raw_line, error.line_number, error.source, error.member) == ("bad", 2, None, None)
    assert isinstance(error.original, jsonl.RecordDecodeError)
    assert error.__cause__ is error.original


def test_record_error_message_locates_the_line():
    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.loads('{"a": 1}\n{"b": 2}\n{bad\n'))
    error = excinfo.value
    assert str(error) == "line 3: {}".format(error.original)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("bad\n", "bad"),
        ("bad  \n", "bad  "),
        ("bad", "bad"),
        ("bad\r\n", "bad"),
        ("bad\r\r\n", "bad\r"),
    ],
)
def test_record_error_raw_line_strips_one_line_terminator(line, expected):
    errors = []
    list(jsonl.loads(line, broken=True, on_error=errors.append))
    assert errors[0].raw_line == expected
