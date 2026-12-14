"""Train the orthophoto U-Net from the notebooks working directory.

Run as a script on a GPU host. Training starts at module level and writes
the best validation checkpoint and CSV logs relative to the working directory.
"""

from lightning import Trainer
from src.dm import GeoAICubesDataModule
from src.module import SegmentationModule
from lightning.pytorch.callbacks import ModelCheckpoint
from lightning.pytorch.loggers import CSVLogger
from dotenv import load_dotenv

load_dotenv(override=True)

MAX_EPOCHS = 20
MODEL = "unet"
ENCODER = "resnet18"
LEARNING_RATE = 3e-4

ds = GeoAICubesDataModule(
    cobertes_store = "GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr",
    orto_store = "Geodatacube_orto_2024_2025.zarr",
    label_patch_size = 64,
    input_scale = 4,
    batch_size = 64,
    samples_per_epoch = 500,
    deterministic=False,
    num_workers = 16,
    pin_memory = True,
    val_boxes = [
        {'xmin': 439529.59134360193,
        'xmax': 443206.1617766041,
        'ymin': 4614180.94589203,
        'ymax': 4616993.275469927}
    ]
)

module = SegmentationModule(
    model_name="unet", 
    encoder_name="resnet18", 
    num_classes=42,
    learning_rate=3e-4
)

trainer = Trainer(
    max_epochs=MAX_EPOCHS,
    accelerator="gpu",
    devices=1,
    precision="16-mixed",
    logger=CSVLogger(save_dir="lightning_logs"),
    callbacks=[ModelCheckpoint(
        monitor="val_iou", 
        mode="max", 
        save_top_k=1, 
        dirpath="checkpoints",
        filename=f"{MODEL}-{ENCODER}-{{epoch:02d}}-{{val_iou:.4f}}"
    )],
)

trainer.fit(module, datamodule=ds)