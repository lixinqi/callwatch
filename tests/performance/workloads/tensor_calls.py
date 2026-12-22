"""Imported only for the optional CPU tensor benchmark."""

import torch


def identity(x):
    return x


def relu(x):
    return torch.relu(x)


def project(x, weight):
    return torch.mm(x, weight)
