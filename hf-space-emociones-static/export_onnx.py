# Convierte LaurenGurgiolo/vit-micro-facial-expressions a ONNX (fp32 + int8) en ./onnx-repo
# y compara contra PyTorch. Requiere: torch transformers onnx onnxruntime
import json, torch, numpy as np, onnxruntime as ort
from transformers import AutoModelForImageClassification, AutoImageProcessor
from onnxruntime.quantization import quantize_dynamic, QuantType
m="LaurenGurgiolo/vit-micro-facial-expressions"; out="onnx-repo"
model=AutoModelForImageClassification.from_pretrained(m, attn_implementation="eager").eval()
names=["anger","disgust","fear","happiness","happy","neutral","sad","sadness","surprise"]
model.config.id2label={i:n for i,n in enumerate(names)}; model.config.label2id={n:i for i,n in enumerate(names)}
model.config.save_pretrained(out); AutoImageProcessor.from_pretrained(m).save_pretrained(out)
x=torch.randn(1,3,224,224)
class W(torch.nn.Module):
    def __init__(s,m): super().__init__(); s.m=m
    def forward(s,pixel_values): return s.m(pixel_values=pixel_values).logits
torch.onnx.export(W(model),(x,),f"{out}/onnx/model.onnx",input_names=["pixel_values"],output_names=["logits"],
    dynamic_axes={"pixel_values":{0:"batch_size"},"logits":{0:"batch_size"}},opset_version=17,dynamo=False)
quantize_dynamic(f"{out}/onnx/model.onnx",f"{out}/onnx/model_quantized.onnx",weight_type=QuantType.QUInt8)
x=torch.randn(2,3,224,224)
with torch.no_grad(): ref=model(pixel_values=x).logits.numpy()
for f in ["model","model_quantized"]:
    o=ort.InferenceSession(f"{out}/onnx/{f}.onnx").run(None,{"pixel_values":x.numpy()})[0]
    print(f, "max abs diff", np.abs(o-ref).max(), "argmax igual", (o.argmax(1)==ref.argmax(1)).all())
