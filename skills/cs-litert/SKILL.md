---
name: cs-litert
description: Google AI Edge LiteRT conversion, accuracy-safe quantization (ai-edge-quantizer int8/fp16), Edge TPU NPU operator compliance, and Android zero-copy AHardwareBuffer benchmarking workflow.
---

# ClearSet Google AI Edge LiteRT & NPU Deployment Skill (cs-litert)

Guide model conversion, accuracy-safe quantization, Edge TPU operator verification, and on-device benchmarking based on Google AI Edge (`google-ai-edge/litert-samples`, `ai-edge-torch`, and `ai-edge-quantizer`) engineering standards.

## 1. PyTorch to LiteRT Conversion Workflow

- **Export**: Convert PyTorch `nn.Module` models in eval mode (`model.eval()`) using `ai_edge_torch.convert(model, sample_args)` with static spatial tensor shapes (for example, `$[1, 3, 256, 256]$`) to guarantee $100\%$ Edge TPU compiler compatibility.
- **Layout**: Enforce NHWC memory layout boundaries or explicit channel-last conversion so mobile GPU and NPU delegates avoid runtime transpose insertions.
- **Validation**: Compare float32 PyTorch reference outputs against float32 `.tflite` / `.litert` interpreter outputs on a held-out calibration batch before applying quantization.

```python
import ai_edge_torch
import torch

model.eval()
sample_input = (torch.randn(1, 3, 256, 256),)
edge_model = ai_edge_torch.convert(model, sample_input)
edge_model.export("model_fp32.tflite")
```

## 2. Accuracy-Safe Quantization (ai-edge-quantizer)

- **Calibration**: Use a representative dataset generator ($100$ to $500$ real domain samples) when configuring full-integer `int8` Post-Training Quantization (PTQ) or Quantization-Aware Training (QAT).
- **Sensitivity**: Profile per-layer quantization error (Cosine Similarity $\ge 0.99$ and PSNR $\ge 35\text{ dB}$); keep high-sensitivity output heads or normalization layers in `fp16` or `fp32` if mixed-precision is supported by the target delegate.
- **Perturbation**: When quantizing adversarial perturbation generators ($\epsilon$-ball constrained outputs), verify that final `tanh` or clamping scaling factors preserve the exact $L_\infty$ bound after `int8` dequantization.

## 3. Edge TPU & Mobile NPU Operator Compliance

- **Allowed**: Standard $2\text{D}$ convolutions (`Conv2d`), depthwise separable convolutions, residual additions (`Add`), `ReLU` / `ReLU6` / `HardSwish`, and bilinear or nearest upsampling with static integer scale factors.
- **Forbidden**: Dynamic control flow, dynamic tensor shapes, $5\text{D}$ volumetric tensors, unsupported custom ops, or unaligned kernel strides that force CPU fallback partitions.
- **Partitioning**: Inspect delegate compilation logs to verify that $100\%$ of compute nodes fuse into a single NPU delegate subgraph with $0$ CPU fallback partitions.

## 4. On-Device Benchmarking & Zero-Copy Pipeline

- **Latency**: Profile compiled `.tflite` models on target hardware via `benchmark_model` across CPU, GPU, and NPU (`use_nnapi=true` or Google Tensor Edge TPU delegate), recording warmup, steady-state p50/p99 latency ($< 15\text{ ms}$ target), and peak RSS memory.
- **Zero-Copy**: Bind Android `CameraX` / `ImageReader` hardware buffers directly to LiteRT tensor buffers via `AHardwareBuffer` and `C++` JNI to eliminate CPU-to-GPU/NPU byte-copy overhead during real-time inference.
- **Verification**: Log all benchmark exit codes and latency metrics into ClearSet via `cs-gate` so hardware regressions are tracked deterministically in `.cs/cs_turns.db`.
