"""Fixed-shape query replay. The embedding inference lock owns all buffers."""
import logging

import torch
from torch.nn.functional import normalize

logger = logging.getLogger("semantix")


class QueryGraphs:
    MAX_SHAPES = 8
    MAX_TOKENS = 256
    MIN_REQUESTS = 4

    def __init__(self):
        self.seen = {}
        self.samples = {}
        self.entries = {}
        self.disabled = False

    @staticmethod
    def _warm(model, enc, device):
        stream = torch.cuda.Stream(device=device)
        stream.wait_stream(torch.cuda.current_stream(device))
        with torch.cuda.stream(stream):
            inputs = {k: v.to(device) for k, v in enc.items()}
            # Warm the side stream with the unmodified model and preserve its answer.
            reference = normalize(model(**inputs).last_hidden_state[:, 0].float(), dim=-1)
            return (stream, inputs, reference), reference.cpu().tolist()

    @staticmethod
    def _capture(model, sample):
        stream, inputs, reference = sample
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.stream(stream):
            graph.capture_begin(capture_error_mode="thread_local")
            try:
                # Padded XLM-R SDPA normally expands this boolean mask after a
                # data-dependent all() check. Keep the mask values dynamic on replay.
                mask = inputs["attention_mask"]
                expanded = mask[:, None, None, :].bool().expand(-1, 1, mask.size(1), -1)
                hidden = model(**{**inputs, "attention_mask": expanded}).last_hidden_state
                output = normalize(hidden[:, 0].float(), dim=-1)
            finally:
                graph.capture_end()
            graph.replay()
            if not torch.equal(reference, output):
                raise ValueError("CUDA query graph failed equality check")
            return graph, inputs, output

    def try_encode(self, model, enc, device):
        mask = enc["attention_mask"]  # still on the host
        length = mask.size(1)
        if self.disabled or mask.size(0) != 1 or length > self.MAX_TOKENS or bool(mask.all()):
            return None
        try:
            if length not in self.entries:
                if len(self.entries) >= self.MAX_SHAPES:
                    return None
                self.seen[length] = self.seen.get(length, 0) + 1
                if self.seen[length] < self.MIN_REQUESTS - 1:
                    return None
                if torch.cuda.mem_get_info(device)[0] < 1024 ** 3:
                    self.seen.clear()
                    self.samples.clear()
                    return None
                # Use the previous real query as the reference so no single request
                # pays for both eager inference and graph capture.
                if length not in self.samples:
                    self.samples[length], result = self._warm(model, enc, device)
                    return result
                self.entries[length] = self._capture(model, self.samples.pop(length))
                if len(self.entries) >= self.MAX_SHAPES:
                    self.samples.clear()
            graph, inputs, output = self.entries[length]
            for key, buf in inputs.items():
                buf.copy_(enc[key], non_blocking=True)
            graph.replay()
            return output.cpu().tolist()
        except Exception as exc:
            # Retry this request eagerly. Only an eager failure can trigger CPU fallback.
            self.disabled = True
            self.entries.clear()
            self.samples.clear()
            logger.warning("CUDA query replay disabled (%s), using eager inference", type(exc).__name__)
            return None
