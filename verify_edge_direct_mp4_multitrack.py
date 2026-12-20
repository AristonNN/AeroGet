"""Real isolated Edge test using the legacy two-language sample as the first player."""
import verify_edge_player_float as harness
from verify_direct_mp4_multitrack import build_multitrack

ordinary = harness.build_fixture
def fixture(root,audio):
    result=ordinary(root,audio)
    result["/direct.mp4"]=build_multitrack(root).read_bytes()
    return result
harness.build_fixture=fixture
if __name__=="__main__":
    harness.verify(True)
