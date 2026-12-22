"""FP32 ResNet-18 inference workload for the competition VM benchmark."""

import torch
from torchvision.models import resnet18
from vizdoom_battle.game_io import SafeAction


class CnnAgent:
    def __init__(self, seed):
        torch.manual_seed(seed)
        torch.set_num_threads(1)
        torch.set_num_interop_threads(1)
        self.model = resnet18(weights=None, num_classes=12).eval()
        self.infer(bytes(3 * 120 * 160))

    def reset(self, io):
        pass

    @torch.inference_mode()
    def infer(self, rgb):
        image = torch.frombuffer(bytearray(rgb), dtype=torch.uint8).view(1, 3, 120, 160)
        return self.model(image.float().div_(255)).argmax().item()

    def act(self, observation):
        output = self.infer(observation.image)
        forward, left, right = output % 3 == 0, output % 3 == 1, output % 3 == 2
        turn = -2.0 if left else 2.0 if right else 0.0
        return SafeAction((int(forward), 0, int(left), int(right), 1, 0, 0), turn, 0)

    def close(self):
        pass


def create_agent(seed):
    return CnnAgent(seed)
