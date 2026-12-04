import lightning as L
import pytocth_segmentation_models as smp
import torch

class SegmentationModule(L.LightningModule):
    def __init__(self, model_name: str, num_classes: int, learning_rate: float = 1e-3):
        super().__init__()
        self.model = smp.create_model(model_name, encoder_weights="imagenet", classes=num_classes)
        self.criterion = smp.losses.FocalLoss(mode="multiclass", ignore_index=255)
        self.learning_rate = learning_rate

    def forward(self, x):
        return self.model(x)

    def shared_step(self, batch, batch_idx):
        x, y = batch
        y_hat = self(x)
        loss = self.criterion(y_hat, y)
        return loss

    def training_step(self, batch, batch_idx):
        loss = self.shared_step(batch, batch_idx)
        self.log("train_loss", loss)
        return loss

    def validation_step(self, batch, batch_idx):
        loss = self.shared_step(batch, batch_idx)
        self.log("val_loss", loss)
        return loss

    def configure_optimizers(self):
        optimizer = torch.optim.Adam(self.model.parameters(), lr=self.learning_rate)
        return optimizer