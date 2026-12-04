import lightning as L
from torch.utils.data import DataLoader

class Dataset(torch.utils.data.Dataset):
    def __init__(self, data_dir: str, split: str):
        self.data_dir = data_dir
        self.split = split
        self.dataset = load_dataset(self.data_dir, self.split)

    def __len__(self):
        return len(self.dataset)

    def __getitem__(self, idx):
        return self.dataset[idx]

class GeoAICubesDataModule(L.LightningDataModule):
    def __init__(self, data_dir: str, batch_size: int = 16, num_workers: int = 4):
        super().__init__()
        self.data_dir = data_dir
        self.batch_size = batch_size
        self.num_workers = num_workers

    def setup(self, stage: str):
        self.train_dataset = GeoAICubesDataset(self.data_dir, split="train")
        self.val_dataset = GeoAICubesDataset(self.data_dir, split="val")

    def train_dataloader(self):
        return DataLoader(self.train_dataset, batch_size=self.batch_size, num_workers=self.num_workers)

    def val_dataloader(self):
        return DataLoader(self.val_dataset, batch_size=self.batch_size, num_workers=self.num_workers)