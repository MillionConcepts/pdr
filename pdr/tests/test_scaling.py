import numpy as np

import pdr
from pdr._scaling import find_special_constants, mask_specials
from pdr.parselabel.pds3 import parse_pvl

RNG = np.random.default_rng()

STUB = """
OBJECT =                    IMAGE
    INVALID_CONSTANT =      33
END_OBJECT
END
"""


def test_find_special_constants():
    meta = pdr.Metadata(parse_pvl(STUB), 'PDS3')
    arr = RNG.choice(np.array([33, -32766, 100]), (100, 100))
    specials = find_special_constants(meta, arr.astype(np.int16), 'IMAGE')
    assert specials == {"INVALID_CONSTANT": 33, "ISIS_LOW_INST_SAT": -32766}


def test_mask_specials_preserves_existing_mask():
    arr = np.ma.masked_array(
        np.array([1.0, 2.0, 33.0, np.nan, 5.0]),
        mask=[True, False, False, False, False],
    )
    masked = mask_specials(arr, [33.0, np.nan])
    assert masked.mask.tolist() == [True, False, True, True, False]
    plain = mask_specials(np.array([1, 33, 2]), [33])
    assert plain.mask.tolist() == [False, True, False]
