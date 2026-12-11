"""Interop against the installed Hermes MemoryStore, using only synthetic homes."""
from pathlib import Path

import pytest
from hermes_dreaming import memory_io


@pytest.mark.parametrize('target', ['memory', 'user'])
def test_hermes_and_dreaming_round_trip(tmp_path, monkeypatch, target):
    MemoryStore = pytest.importorskip('tools.memory_tool_store').MemoryStore
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / '.hermes'))
    store = MemoryStore()
    first = '- Always retain this directive.\nAdditional context with § inside.'
    assert store.add(target, first)['success']
    path = store._path_for(target)
    assert memory_io.apply_add(path, '- New fact.').ok
    store.load_from_disk()
    assert store._entries_for(target) == [first, '- New fact.']
    assert memory_io._parse_entries(path.read_text()) == [first, '- New fact.']
    assert memory_io.apply_replace(path, first, '- Updated directive.').ok
    assert memory_io.apply_remove(path, '- New fact.').ok
    store.load_from_disk()
    assert store._entries_for(target) == ['- Updated directive.']
    assert store.add(target, 'Another fact')['success']
    assert memory_io._parse_entries(path.read_text()) == ['- Updated directive.', 'Another fact']


@pytest.mark.parametrize('target', ['memory', 'user'])
@pytest.mark.parametrize('operation', ['add_empty', 'add', 'replace', 'remove'])
def test_bom_memory_operations_match_hermes_and_preserve_bytes(tmp_path, monkeypatch, target, operation):
    MemoryStore = pytest.importorskip('tools.memory_tool_store').MemoryStore
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / '.hermes'))
    store = MemoryStore()
    path = store._path_for(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = '' if operation == 'add_empty' else '  café first  \n§\nsecond café'
    path.write_bytes(b'\xef\xbb\xbf' + original.encode('utf-8'))
    monkeypatch.setattr(memory_io, 'MEMORY_MD' if target == 'memory' else 'USER_MD', path)
    store.load_from_disk()
    current = memory_io.read(target)
    assert current.entries == store._entries_for(target)
    assert current.raw == original
    if operation == 'add_empty':
        result = memory_io.apply_add(path, 'new')
        expected = 'new'
    elif operation == 'add':
        result = memory_io.apply_add(path, 'new')
        expected = original + '\n§\nnew'
    elif operation == 'replace':
        result = memory_io.apply_replace(path, 'café first', 'updated')
        expected = '  updated  \n§\nsecond café'
    else:
        result = memory_io.apply_remove(path, 'café first')
        expected = 'second café'
    assert result.ok, result.error
    assert path.read_bytes() == b'\xef\xbb\xbf' + expected.encode('utf-8')
    store.load_from_disk()
    assert store._entries_for(target) == memory_io.read(target).entries


@pytest.mark.parametrize('target', ['memory', 'user'])
@pytest.mark.parametrize('operation', ['add', 'replace', 'remove'])
def test_leading_feff_boundary_never_loses_entries(tmp_path, monkeypatch, target, operation):
    MemoryStore = pytest.importorskip('tools.memory_tool_store').MemoryStore
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / '.hermes'))
    store = MemoryStore()
    path = store._path_for(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = {'add': '', 'replace': 'first', 'remove': 'first\n§\n\ufeffsecond'}[operation]
    path.write_bytes(original.encode('utf-8'))
    monkeypatch.setattr(memory_io, 'MEMORY_MD' if target == 'memory' else 'USER_MD', path)
    if operation == 'add':
        result = memory_io.apply_add(path, '\ufeffnew')
        expected = ['\ufeffnew']
    elif operation == 'replace':
        result = memory_io.apply_replace(path, 'first', '\ufeffnew')
        expected = ['\ufeffnew']
    else:
        result = memory_io.apply_remove(path, 'first')
        expected = ['\ufeffsecond']
    if result.ok:
        store.load_from_disk()
        assert store._entries_for(target) == expected
        assert memory_io.read(target).entries == expected
    else:
        assert path.read_bytes() == original.encode('utf-8')


@pytest.mark.parametrize('bom', [b'', b'\xef\xbb\xbf'])
def test_interior_feff_survives_mutations(tmp_path, monkeypatch, bom):
    MemoryStore = pytest.importorskip('tools.memory_tool_store').MemoryStore
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / '.hermes'))
    store = MemoryStore()
    path = store._path_for('memory')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bom + 'first\n§\n\ufeffsecond'.encode('utf-8'))
    assert memory_io.apply_add(path, 'third\ufeffvalue').ok
    assert memory_io.apply_replace(path, 'first', 'updated').ok
    store.load_from_disk()
    assert store._entries_for('memory') == ['updated', '\ufeffsecond', 'third\ufeffvalue']
    assert path.read_bytes().startswith(bom + b'updated')


def test_undelimited_multiline_is_one_entry_and_partial_mutations_refused(tmp_path):
    path = tmp_path / 'MEMORY.md'
    original = '- First.\n- Second.\ncontext\n'
    path.write_text(original)
    assert memory_io._parse_entries(original) == [original.strip()]
    assert not memory_io.apply_remove(path, '- First.').ok
    assert not memory_io.apply_replace(path, '- Second.', 'replacement').ok
    assert path.read_text() == original
    assert memory_io.apply_add(path, 'new').ok
    assert path.read_text() == original + '\n§\nnew'


def test_add_refuses_boundary_delimiter_that_changes_existing_entry(tmp_path):
    path = tmp_path / 'MEMORY.md'
    original = 'fact\n§'
    path.write_text(original)
    assert not memory_io.apply_add(path, 'new').ok
    assert path.read_text() == original


def test_crlf_file_is_not_normalized_by_mutation(tmp_path):
    path = tmp_path / 'MEMORY.md'
    original = b'first\r\nsecond\r\n'
    path.write_bytes(original)
    assert not memory_io.apply_add(path, 'new').ok
    assert path.read_bytes() == original


def test_remove_refuses_boundary_delimiter_that_changes_sibling(tmp_path):
    path = tmp_path / 'MEMORY.md'
    original = 'fact\n§\nremove\n§\n§\nend'
    path.write_text(original)
    before = memory_io._parse_entries(original)
    result = memory_io.apply_remove(path, 'remove')
    if result.ok:
        assert memory_io._parse_entries(path.read_text()) == [before[0], *before[2:]]
    else:
        assert path.read_text() == original


def test_duplicate_exact_entries_and_embedded_delimiters_fail_closed(tmp_path):
    path = tmp_path / 'MEMORY.md'
    original = 'duplicate\n§\nduplicate'
    path.write_text(original)
    assert not memory_io.apply_remove(path, 'duplicate').ok
    assert not memory_io.apply_replace(path, 'duplicate', 'new').ok
    assert not memory_io.apply_add(path, 'new\n§\nother').ok
    assert not memory_io.apply_replace(path, 'duplicate', 'new\n§\nother').ok
    assert path.read_text() == original
