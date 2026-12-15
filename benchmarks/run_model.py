"""An eager CPU target for the --operators CLI example."""
import torch
from inputs.model import Network

torch.set_num_threads(1)
torch.manual_seed(42)
with torch.no_grad():
    Network().eval()(torch.randn(1, 128, 256))
