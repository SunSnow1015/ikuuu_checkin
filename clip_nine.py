"""可选的本地 CLIP 九宫格（nine）识别。默认关闭，只有显式启用且模型齐备时才加载重依赖。

两阶段：提示图标 image_embed vs 词表 text_embed 认类别；再用类别名的照片模板 text_embed
排序 9 格照片，取 top-nine_nums。第 k 名与第 k+1 名余弦差低于 MIN_MARGIN 时弃答（换一张验证码），
不提交猜测结果。配置（L/14@224 + crop/letterbox TTA + 照片模板集成 + 0.02 门控）来自离线测评。
"""
import importlib.util
from pathlib import Path

MIN_MARGIN = 0.02

VOCAB = [
    "swing", "ladybug", "globe", "pen", "pencil", "helmet", "lamp", "scissors",
    "button", "key", "whistle", "keyboard", "cat", "rabbit", "dog", "bird", "fish",
    "car", "bus", "bicycle", "motorcycle", "airplane", "boat", "train", "chair",
    "table", "bed", "sofa", "cup", "bottle", "bowl", "plate", "fork", "spoon",
    "knife", "clock", "watch", "phone", "laptop", "camera", "book", "bag",
    "backpack", "umbrella", "hat", "shoe", "sock", "shirt", "dress", "glove",
    "scarf", "ring", "necklace", "crown", "flower", "tree", "leaf", "apple",
    "banana", "orange", "grape", "strawberry", "carrot", "bread", "cake", "pizza",
    "egg", "cheese", "ice cream", "coffee", "teapot", "hammer", "screwdriver",
    "wrench", "pliers", "saw", "drill", "gear", "battery", "magnet", "compass",
    "map", "flag", "balloon", "kite", "teddy bear", "doll", "ball", "basketball",
    "football", "guitar", "piano", "violin", "drum", "trumpet", "microphone",
    "headphone", "speaker", "television", "monitor", "mouse", "printer",
    "bridge", "zipper", "calculator", "pig", "computer mouse", "toy block",
    "camel", "butterfly", "tiger", "turtle", "cow", "giraffe", "chicken",
    "rooster", "ambulance", "necktie", "lego",
    "penguin", "power strip", "lipstick", "shuttlecock", "fly swatter",
    "sheep", "flashlight", "pipe", "rocket", "axe", "stethoscope",
    "soccer ball", "lion",
    "stapler", "wallet", "comb", "wheelchair", "fountain", "telescope",
    "kettle", "refrigerator", "monkey", "kangaroo", "deer",
    "suitcase", "panda", "steering wheel", "traffic light", "glasses",
    "billiard", "manhole",
]
ICON_TEMPLATES = ["an icon of a {}", "a line drawing of a {}", "a sketch of a {}"]
ICON_STYLES = {
    "default": ICON_TEMPLATES,
    "line": ["a line drawing of a {}", "a black outline of a {}", "a simple line icon of a {}"],
    "silhouette": ["a black silhouette of a {}", "a solid black icon of a {}", "a black shape of a {}"],
    "ensemble": ICON_TEMPLATES + [
        "a black silhouette of a {}", "a solid black icon of a {}",
        "a pictogram of a {}", "a black icon on white background of a {}",
    ],
}
PHOTO_TEMPLATE = "a photo of a {}"
PHOTO_STYLES = {
    "default": [PHOTO_TEMPLATE],
    "ensemble": [PHOTO_TEMPLATE, "a close-up photo of a {}", "a picture of a {}",
                 "a photo of the object {}"],
}

CLIP_MEAN = (0.48145466, 0.4578275, 0.40821073)
CLIP_STD = (0.26862954, 0.26130258, 0.27577711)

VISION_NAMES = ("clip_vit_l14_vision.onnx", "vision.onnx")
TEXT_NAMES = ("clip_vit_l14_text.onnx", "text.onnx")
TOKENIZER_NAMES = ("tokenizer.json", "tokenizer/tokenizer.json")

_NUMPY = None


def _numpy():
    global _NUMPY
    if _NUMPY is None:
        import numpy
        _NUMPY = numpy
    return _NUMPY


def _find(directory, names):
    for name in names:
        path = directory / name
        if path.is_file():
            return path
    return None


def model_paths(model_dir):
    if not model_dir:
        return None
    directory = Path(model_dir)
    vision = _find(directory, VISION_NAMES)
    text = _find(directory, TEXT_NAMES)
    tokenizer = _find(directory, TOKENIZER_NAMES)
    if not vision or not text or not tokenizer:
        return None
    return vision, text, tokenizer.parent


def available(model_dir):
    if model_paths(model_dir) is None:
        return False
    return all(importlib.util.find_spec(name) is not None
               for name in ("numpy", "PIL", "onnxruntime", "transformers"))


def select_cells(sims, k, min_margin=MIN_MARGIN):
    if not 1 <= k < len(sims):
        return None
    order = sorted(range(len(sims)), key=lambda i: -sims[i])
    if sims[order[k - 1]] - sims[order[k]] < min_margin:
        return None
    return sorted(order[:k])


def cell_centers(indices, image_size):
    width, height = image_size
    cw, ch = width / 3, height / 3
    return [((i % 3 + 0.5) * cw, (i // 3 + 0.5) * ch) for i in indices]


def preprocess(image, size=224, mode="crop"):
    np = _numpy()
    from PIL import Image

    # 透明底线稿必须先合成到白底，否则 convert('RGB') 会把透明变黑、图标信息全丢。
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        white = Image.new("RGBA", image.size, (255, 255, 255, 255))
        image = Image.alpha_composite(white, image)
    image = image.convert("RGB")
    w, h = image.size
    if mode == "letterbox":
        scale = size / max(w, h)
        image = image.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BICUBIC)
        canvas = Image.new("RGB", (size, size), (255, 255, 255))
        canvas.paste(image, ((size - image.size[0]) // 2, (size - image.size[1]) // 2))
        image = canvas
    else:
        scale = size / min(w, h)
        image = image.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BICUBIC)
        w, h = image.size
        left, top = (w - size) // 2, (h - size) // 2
        image = image.crop((left, top, left + size, top + size))
    arr = np.asarray(image, dtype=np.float32) / 255.0
    arr = (arr - np.array(CLIP_MEAN, dtype=np.float32)) / np.array(CLIP_STD, dtype=np.float32)
    return arr.transpose(2, 0, 1)


def split_cells(background, grid=3):
    w, h = background.size
    cw, ch = w / grid, h / grid
    return [
        background.crop((round(c * cw), round(r * ch), round((c + 1) * cw), round((r + 1) * ch)))
        for r in range(grid) for c in range(grid)
    ]


def l2(x):
    np = _numpy()
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


class Clip:
    def __init__(self, vision, text=None, tokenizer_dir=None):
        import onnxruntime as ort

        self.vision = ort.InferenceSession(str(vision), providers=["CPUExecutionProvider"])
        self.text = ort.InferenceSession(str(text), providers=["CPUExecutionProvider"]) if text else None
        self.tokenizer = None
        if text and tokenizer_dir:
            from transformers import AutoTokenizer
            self.tokenizer = AutoTokenizer.from_pretrained(str(tokenizer_dir))

    def image_embeds(self, images, size=224, prep="crop", tta=False):
        np = _numpy()
        modes = ["crop", "letterbox"] if tta else [prep]
        acc = []
        for m in modes:
            batch = np.stack([preprocess(im, size, m) for im in images]).astype(np.float32)
            (e,) = self.vision.run(["image_embeds"], {"pixel_values": batch})
            acc.append(l2(e))
        return l2(np.mean(acc, axis=0)) if len(acc) > 1 else acc[0]

    def text_embeds(self, prompts):
        np = _numpy()
        enc = self.tokenizer(prompts, padding="max_length", max_length=77,
                             truncation=True, return_tensors="np")
        (e,) = self.text.run(["text_embeds"], {"input_ids": enc["input_ids"].astype(np.int64)})
        return l2(e)

    def category_embeds(self, words, templates):
        np = _numpy()
        acc = []
        for w in words:
            em = self.text_embeds([t.format(w) for t in templates])
            acc.append(l2(em.mean(axis=0)))
        return np.stack(acc)


class NineClip:
    def __init__(self, model_dir, min_margin=MIN_MARGIN, image_size=224):
        paths = model_paths(model_dir)
        if paths is None:
            raise FileNotFoundError('缺少 CLIP 模型文件，请准备 vision/text ONNX 与 tokenizer')
        self.vision, self.text, self.tokenizer_dir = paths
        self.min_margin = min_margin
        self.image_size = image_size
        self._clip = None
        self._vocab_embeds = None

    def _load(self):
        if self._clip is None:
            self._clip = Clip(self.vision, self.text, self.tokenizer_dir)
            self._vocab_embeds = self._clip.category_embeds(VOCAB, ICON_STYLES["default"])

    def recognize(self, background, prompt, nine_nums):
        import io

        from PIL import Image

        from captcha_images import RecognitionError

        if not isinstance(nine_nums, int) or not 1 <= nine_nums < 9:
            raise RecognitionError('九宫格目标数量异常：' + str(nine_nums))
        self._load()
        image = Image.open(io.BytesIO(background))
        cells = split_cells(image)
        if len(cells) != 9:
            raise RecognitionError('九宫格背景切分异常')
        embeds = self._clip.image_embeds([Image.open(io.BytesIO(prompt))] + cells,
                                         size=self.image_size, tta=True)
        np = _numpy()
        category = VOCAB[int(np.argmax(self._vocab_embeds @ embeds[0]))]
        text_embed = self._clip.category_embeds([category], PHOTO_STYLES["ensemble"])[0]
        sims = embeds[1:] @ text_embed
        chosen = select_cells(sims, nine_nums, self.min_margin)
        if chosen is None:
            raise RecognitionError(f'九宫格置信度不足（类别 {category}，margin < {self.min_margin}），弃答换题')
        return cell_centers(chosen, image.size), image.size