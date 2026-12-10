import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import pdr

IMPATH = Path(__file__).parent / 'data'
RNG = np.random.default_rng()

try:
    import asdf
    asdf_available = True
except ImportError:
    asdf_available = False
try:
    import astropy.table
    import asdf_astropy  # noqa: F401  needed to (de)serialize tables
    asdf_tables_available = True
except ImportError:
    asdf_tables_available = False

needs_asdf = pytest.mark.skipif(
    not asdf_available, reason="asdf not available"
)
needs_asdf_tables = pytest.mark.skipif(
    not (asdf_available and asdf_tables_available),
    reason="asdf, asdf-astropy, and astropy not all available"
)


def write_asdf(path, tree):
    with asdf.AsdfFile(tree) as af:
        af.write_to(path)
    return path


@needs_asdf
def test_array_roundtrip(tmp_path):
    arr = RNG.poisson(100, (100, 100)).astype(np.uint8)
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', {'sci': arr}))
    assert data.standard == 'ASDF'
    assert data.keys() == ['sci']
    assert np.all(data.sci == arr)
    assert data['sci'].dtype == arr.dtype
    assert isinstance(data.sci, np.ndarray)


@needs_asdf
def test_nested_objects_lazy_and_scaling(tmp_path):
    sci, err = np.ones((4, 5), dtype='f4'), np.zeros((4, 5), dtype='f4')
    tree = {
        'roman': {'data': sci, 'err': err, 'meta': {'telescope': 'ROMAN'}},
        'stack': [np.arange(3), np.arange(4)],
        'comment': 'hello',
    }
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', tree))
    assert data.keys() == [
        'roman/data', 'roman/err', 'stack/0', 'stack/1'
    ]
    # nothing loaded until requested
    assert data.unloaded() == tuple(data.keys())
    assert np.all(data['roman/data'] == sci)
    assert data.unloaded() == ('roman/err', 'stack/0', 'stack/1')
    # arrays are returned as stored, with no scaling
    assert data.get_scaled('roman/data') is data['roman/data']
    data.load('all')
    assert data.unloaded() == ()
    assert np.all(data['stack/1'] == np.arange(4))



@needs_asdf
@pytest.mark.parametrize('compression', ['zlib', 'bzp2', 'lz4'])
def test_compressed_array_roundtrip(tmp_path, compression):
    if compression == 'lz4':
        pytest.importorskip('lz4')
    arr = RNG.poisson(100, (50, 60)).astype(np.int32)
    path = tmp_path / 'temp.asdf'
    with asdf.AsdfFile({'sci': arr}) as af:
        af.write_to(path, all_array_compression=compression)
    data = pdr.read(path)
    assert np.array_equal(data.sci, arr)
    assert data.sci.dtype == arr.dtype


@needs_asdf
def test_masked_array_get_scaled_and_show(tmp_path):
    mask = [[False, True, False], [False, False, True]]
    arr = np.ma.masked_array(np.arange(6.0).reshape(2, 3), mask=mask)
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', {'m': arr}))
    scaled = data.get_scaled('m')
    assert scaled is data['m']
    assert isinstance(scaled, np.ma.MaskedArray)
    assert scaled.mask.tolist() == mask
    pytest.importorskip('PIL')
    data.show('m')

@needs_asdf_tables
@pytest.mark.parametrize('scaled', [True, False, 'both'])
def test_dump_browse_nested_objects(tmp_path, scaled):
    pytest.importorskip('PIL')
    image = np.arange(20, dtype=np.uint8).reshape(4, 5)
    table = astropy.table.Table({'a': [1, 2]})
    tree = {'roman': {'science': {'image': image, 'table': table}}}
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', tree))
    data.load('all')

    data.dump_browse(outpath=tmp_path, scaled=scaled)

    names = ['temp_roman_science_image.jpg']
    if scaled == 'both':
        names = [
            'temp_roman_science_image_scaled.jpg',
            'temp_roman_science_image_unscaled.jpg',
        ]
    assert all((tmp_path / name).is_file() for name in names)
    csv = pd.read_csv(tmp_path / 'temp_roman_science_table.csv')
    assert csv['a'].tolist() == [1, 2]
    assert data.keys() == ['roman/science/image', 'roman/science/table']
    assert np.array_equal(data['roman/science/image'], image)


@needs_asdf
def test_metadata(tmp_path):
    tree = {
        'arr': np.arange(10),
        'meta': {'telescope': 'ROMAN', 'nested': {'depth': 2}},
        'values': [1, 2, 3],
        'count': 7,
        3: 'integer key',
    }
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', tree))
    assert data.keys() == ['arr']
    assert data.metaget('telescope') == 'ROMAN'
    assert data.metaget('depth') == 2
    assert data.metaget('count') == 7
    assert data.metaget('3') == 'integer key'
    assert data.metablock('nested') == {'depth': 2}
    assert data.metaget('nonexistent') is None
    # data objects are not duplicated into metadata
    assert data.metaget('arr') is None
    assert data.metadata.standard == 'ASDF'


@needs_asdf
def test_shared_references(tmp_path):
    shared = {'x': 1}
    arr = np.arange(3)
    tree = {'a': shared, 'b': shared, 'arr1': arr, 'arr2': arr}
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', tree))
    assert set(data.keys()) == {'arr1', 'arr2'}
    assert np.all(data.arr1 == data.arr2)


@needs_asdf_tables
def test_tables(tmp_path):
    table = astropy.table.Table(
        {'a': np.arange(5), 'b': np.linspace(0, 1, 5)}
    )
    tree = {'cat': table, 'arr': np.arange(3)}
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', tree))
    assert sorted(data.keys()) == ['arr', 'cat']
    assert isinstance(data.cat, pd.DataFrame)
    assert list(data.cat.columns) == ['a', 'b']
    assert np.all(data.cat['a'] == np.arange(5))
    assert isinstance(data.arr, np.ndarray)


@needs_asdf_tables
def test_table_with_multidimensional_column(tmp_path):
    table = astropy.table.Table({
        'a': np.arange(4), 'b': np.arange(8).reshape(4, 2)
    })
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', {'cat': table}))
    assert isinstance(data.cat, pd.DataFrame)
    assert len(data.cat) == 4
    assert data.cat.shape[1] == 3


@needs_asdf_tables
def test_real_file():
    data = pdr.read(IMPATH / 'toy_array_and_table.asdf')
    assert data.standard == 'ASDF'
    assert data.keys() == ['data/array', 'data/table']
    assert data.unloaded() == ('data/array', 'data/table')
    assert data['data/array'].shape == (10, 10)
    assert isinstance(data['data/table'], pd.DataFrame)
    assert data.metaget('author') == 'The ASDF Developers'


@needs_asdf_tables
def test_quantities(tmp_path):
    import astropy.units as u

    tree = {
        'meta': {'exposure_time': 30 * u.s},
        'wavelengths': np.linspace(1, 2, 5) * u.um,
    }
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', tree))
    # scalar Quantities are metadata; array Quantities are data objects
    assert data.keys() == ['wavelengths']
    assert data.metaget('exposure_time') == 30 * u.s
    assert type(data.wavelengths) is np.ndarray
    assert np.allclose(data.wavelengths, np.linspace(1, 2, 5))


@needs_asdf
def test_masked_array(tmp_path):
    arr = np.ma.masked_array([1, 2, 3], mask=[False, True, False])
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', {'masked': arr}))
    assert isinstance(data.masked, np.ma.MaskedArray)
    assert list(data.masked.mask) == [False, True, False]


@needs_asdf
def test_names_colliding_with_data_attributes(tmp_path):
    tree = {'index': np.arange(3), 'index_': np.arange(4), 'load': np.ones(2)}
    data = pdr.read(write_asdf(tmp_path / 'temp.asdf', tree))
    # 'index_' keeps its own name; 'index' has to skip past it
    assert data.keys() == ['index__', 'index_', 'load_']
    assert data.index == data.keys()
    assert callable(data.load)
    assert np.all(data['index__'] == np.arange(3))
    assert np.all(data['index_'] == np.arange(4))
    assert np.all(data['load_'] == np.ones(2))


@needs_asdf_tables
def test_extension_not_installed(tmp_path):
    import astropy.units as u

    fn = write_asdf(tmp_path / 'temp.asdf', {'q': 3 * u.s, 'arr': np.arange(3)})
    # pretend the file was written with an extension we don't have. keep the
    # same length so that the block index stays valid.
    old = b"asdf://astropy.org/astropy/extensions/units"
    new = b"asdf://zzzzzzz.org/zzzzzzz/extensions/units"
    content = fn.read_bytes()
    assert content.count(old) == 1
    fn.write_bytes(content.replace(old, new))
    with pytest.warns(asdf.exceptions.AsdfPackageVersionWarning):
        data = pdr.read(fn)
    assert data.keys() == ['arr']
    assert np.all(data.arr == np.arange(3))


@needs_asdf
def test_not_actually_asdf(tmp_path):
    fn = tmp_path / 'fake.asdf'
    fn.write_text("this is not an ASDF file\n")
    with pytest.raises(OSError):
        pdr.read(fn)


def test_asdf_not_installed(tmp_path, monkeypatch):
    # pretend `import asdf` fails, whether or not it is installed
    monkeypatch.setitem(sys.modules, 'asdf', None)
    fn = tmp_path / 'fake.asdf'
    fn.write_bytes(b"#ASDF 1.0.0\n")
    with pytest.raises(ModuleNotFoundError, match="asdf"):
        pdr.read(fn)


def test_asdf_not_imported_for_other_formats():
    # reading other formats must not import the optional asdf dependency
    code = (
        "import sys, pdr\n"
        f"d = pdr.read(r'{IMPATH / 'squirrel.jpg'}')\n"
        "d.IMAGE\n"
        "assert 'asdf' not in sys.modules\n"
    )
    pytest.importorskip("PIL")
    subprocess.run([sys.executable, "-c", code], check=True)
