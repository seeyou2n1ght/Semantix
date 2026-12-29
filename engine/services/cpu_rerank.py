"""Trace the existing INT8-FFN encoder once, with dynamic batch and sequence lengths."""
import logging
import warnings

import torch

logger = logging.getLogger("semantix")


class _PaddedEncoder(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.embeddings = model.roberta.embeddings
        self.encoder = model.roberta.encoder
        self.classifier = model.classifier

    def forward(self, ids, mask):
        # The caller only sends padded batches, so SDPA always needs the mask.
        expanded = mask[:, None, None, :].bool().expand(-1, 1, mask.size(1), -1)
        hidden = self.encoder(self.embeddings(ids), attention_mask=expanded).last_hidden_state
        return self.classifier(hidden)


def run_trace(trace, ids, mask):
    # Avoid the profiling executor's per-shape warm-up on interactive queries.
    with torch.jit.optimized_execution(False):
        return trace(ids, mask)


@torch.inference_mode()
def build_trace(model):
    config = getattr(model, "config", None)
    if (getattr(config, "model_type", None) != "xlm-roberta" or getattr(config, "is_decoder", True)
            or getattr(config, "_attn_implementation", None) != "sdpa"
            or torch.backends.quantized.engine != "onednn"):
        return None
    try:
        def sample(batch, length):
            ids = torch.arange(5, 5 + batch * length).reshape(batch, length)
            ids[0, length // 2:] = config.pad_token_id
            return ids, ids.ne(config.pad_token_id).long()

        with warnings.catch_warnings():
            # Embedding checks a fixed padding index against the fixed vocabulary size.
            # SDPA tests query length before checking the mask, which is always present.
            # Neither branch depends on the content of a padded XLM-R batch.
            warnings.simplefilter("error", torch.jit.TracerWarning)
            warnings.filterwarnings("ignore", message="Converting a tensor to a Python boolean.*",
                                    category=torch.jit.TracerWarning,
                                    module=r"^(torch\.nn\.functional|transformers\.integrations\.sdpa_attention)$")
            trace = torch.jit.trace(_PaddedEncoder(model).eval(), sample(2, 8), check_trace=False)
        for batch, length in ((2, 8), (3, 37)):
            ids, mask = sample(batch, length)
            reference = model(input_ids=ids, attention_mask=mask).logits
            if not torch.equal(reference, run_trace(trace, ids, mask)):
                raise ValueError("CPU reranker trace failed equality check")
        return trace
    except Exception as exc:
        logger.warning("CPU reranker trace unavailable (%s), using eager inference", type(exc).__name__)
        return None
