# -*- coding: utf-8 -*-
import json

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
    with pytest.raises(json.JSONDecodeError):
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
    with pytest.raises(json.JSONDecodeError):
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
    with pytest.raises(json.JSONDecodeError):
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
    with pytest.raises(json.JSONDecodeError):
        tests.consume(jsonl.loads(text))


def test_record_separator_invalid_after_prefix_raises():
    text = "\x1einvalid\n"
    with pytest.raises(json.JSONDecodeError):
        tests.consume(jsonl.loads(text))


def test_record_separator_invalid_after_prefix_skipped_when_broken():
    text = '\x1e{"a": 1}\n\x1einvalid\n{"b": 2}\n'
    result = list(jsonl.loads(text, broken=True))
    assert result == [{"a": 1}, {"b": 2}]
