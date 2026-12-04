from __future__ import annotations

import lightning as L
import segmentation_models_pytorch as smp
import torch
import torch.nn.functional as F
from torchmetrics.classification import MulticlassJaccardIndex


class _CoarseLabelHead(torch.nn.Module):
    """SMP decoder matches input size; pool logits to 1/``input_scale`` (label grid)."""

    def __init__(self, network: torch.nn.Module, input_scale: int) -> None:
        super().__init__()
        self.network = network
        self.input_scale = input_scale

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        logits = self.network(x)
        scale = self.input_scale
        if scale <= 1:
            return logits

        out_h, out_w = logits.shape[-2:]
        tgt_h, tgt_w = out_h // scale, out_w // scale
        if out_h % scale == 0 and out_w % scale == 0:
            return F.avg_pool2d(logits, kernel_size=scale, stride=scale)

        return F.interpolate(
            logits,
            size=(tgt_h, tgt_w),
            mode="bilinear",
            align_corners=False,
        )


class SegmentationModule(L.LightningModule):
    """SMP UNet outputs full orto resolution; labels are ``input_scale``× coarser.

    Land-cover codes are **1–41**; **0** is no-class (ignored in loss and IoU).
    ``num_classes`` must be **42** so logits align with raw mask values (0…41).
    """

    def __init__(
        self,
        model_name: str,
        num_classes: int = 42,
        learning_rate: float = 1e-3,
        *,
        encoder_name: str = "resnet18",
        in_channels: int = 4,
        input_scale: int = 4,
        encoder_weights: str | None = "imagenet",
        ignore_index: int = 0,
    ) -> None:
        super().__init__()
        if input_scale < 1:
            raise ValueError("input_scale must be >= 1")
        if num_classes < 2:
            raise ValueError("num_classes must be >= 2 (0 = no-class plus at least one label)")

        self.save_hyperparameters()
        self.learning_rate = learning_rate
        self.input_scale = input_scale
        self.ignore_index = ignore_index

        backbone = smp.create_model(
            model_name,
            encoder_name=encoder_name,
            encoder_weights=encoder_weights,
            in_channels=in_channels,
            classes=num_classes,
        )
        self.model = _CoarseLabelHead(backbone, input_scale)
        self.criterion = smp.losses.FocalLoss(
            mode="multiclass",
            ignore_index=ignore_index,
        )
        self.train_iou = MulticlassJaccardIndex(
            num_classes=num_classes,
            ignore_index=ignore_index,
            average="macro",
        )
        self.val_iou = MulticlassJaccardIndex(
            num_classes=num_classes,
            ignore_index=ignore_index,
            average="macro",
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.model(x)

    def _align_to_labels(self, logits: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
        if logits.shape[-2:] == y.shape[-2:]:
            return logits
        return F.interpolate(
            logits,
            size=y.shape[-2:],
            mode="bilinear",
            align_corners=False,
        )

    def _forward_batch(
        self,
        batch: tuple[torch.Tensor, torch.Tensor],
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        x, y = batch
        y_hat = self._align_to_labels(self.model(x), y)
        loss = self.criterion(y_hat, y)
        preds = y_hat.argmax(dim=1)
        return loss, preds, y

    def on_train_epoch_start(self) -> None:
        """Replay the same random patches when Lightning is in overfit mode."""
        trainer = self.trainer
        if trainer is None or not trainer.overfit_batches:
            return
        dm = trainer.datamodule
        train_ds = getattr(dm, "train_ds", None)
        if train_ds is not None and hasattr(train_ds, "reset_rng"):
            train_ds.reset_rng()

    def training_step(self, batch, batch_idx: int) -> torch.Tensor:
        loss, preds, y = self._forward_batch(batch)
        self.train_iou.update(preds, y)
        self.log("train_loss", loss, prog_bar=True, on_step=True, on_epoch=True)
        return loss

    def on_train_epoch_end(self) -> None:
        self.log("train_iou", self.train_iou.compute(), prog_bar=True)
        self.train_iou.reset()

    def validation_step(self, batch, batch_idx: int) -> torch.Tensor:
        loss, preds, y = self._forward_batch(batch)
        self.val_iou.update(preds, y)
        self.log("val_loss", loss, prog_bar=True, on_step=False, on_epoch=True)
        return loss

    def on_validation_epoch_end(self) -> None:
        self.log("val_iou", self.val_iou.compute(), prog_bar=True)
        self.val_iou.reset()

    def configure_optimizers(self) -> torch.optim.Optimizer:
        return torch.optim.Adam(self.model.parameters(), lr=self.learning_rate)