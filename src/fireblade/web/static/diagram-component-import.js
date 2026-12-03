/* Custom artwork stays inside the case as a bounded, normalized PNG. SVG is never mounted. */
const diagramComponentImport = (() => {
  const svgNamespace = "http://www.w3.org/2000/svg";
  const shapes = new Set([
    "svg", "g", "defs", "title", "desc", "path", "rect", "circle", "ellipse", "line",
    "polyline", "polygon", "linearGradient", "radialGradient", "stop", "text", "tspan"
  ]);
  const presentation = new Set([
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity",
    "stroke-linecap", "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray",
    "stroke-dashoffset", "opacity", "color", "clip-rule",
    "stop-color", "stop-opacity", "font-family", "font-size", "font-weight",
    "font-style", "text-anchor", "dominant-baseline", "display", "visibility",
    "vector-effect"
  ]);
  const geometry = new Set([
    "id", "class", "version", "viewBox", "preserveAspectRatio", "width", "height",
    "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry", "d", "points",
    "transform", "gradientTransform", "gradientUnits", "spreadMethod", "fx", "fy",
    "fr", "offset", "dx", "dy", "rotate", "textLength",
    "lengthAdjust", "xmlns", "xmlns:xlink"
  ]);
  const formats = {png:"image/png",jpg:"image/jpeg",jpeg:"image/jpeg",webp:"image/webp",svg:"image/svg+xml"};
  const fail = () => new Error("Unsupported SVG content. Use a simple vector icon or export it as PNG.");
  function safeValue(value) {
    // CSS escapes and external references are excluded, including in inline paint styles.
    if (/[\\@<>]/.test(value) || /(?:https?:|data:|javascript:|file:)/i.test(value)) return false;
    const references = value.match(/url\s*\([^)]*\)/gi) || [];
    return references.every(reference => /^url\(\s*['"]?#[A-Za-z_][\w.:-]*['"]?\s*\)$/i.test(reference))
      && !/url\s*\(/i.test(value.replace(/url\s*\([^)]*\)/gi, ""));
  }
  function safeStyle(value) {
    return value.split(";").filter(part=>part.trim()).every(part=>{
      const separator=part.indexOf(":");
      if(separator<0)return false;
      const name=part.slice(0,separator).trim().toLowerCase(),property=part.slice(separator+1).trim();
      return presentation.has(name)&&safeValue(property);
    });
  }
  function cleanSvg(source) {
    if (/<!DOCTYPE|<!ENTITY|<\?xml-stylesheet/i.test(source)) throw fail();
    const doc = new DOMParser().parseFromString(source,"image/svg+xml");
    const root = doc.documentElement;
    if (root.localName !== "svg" || root.namespaceURI !== svgNamespace || doc.querySelector("parsererror")) throw fail();
    const elements = [root,...root.querySelectorAll("*")];
    if(elements.length>600)throw fail();
    for(const element of elements){
      if(element.namespaceURI!==svgNamespace||!shapes.has(element.localName))throw fail();
      for(const attribute of element.attributes){
        const {name,value}=attribute;
        if(name==="xmlns"||name==="xmlns:xlink"){
          if(value!==svgNamespace&&value!=="http://www.w3.org/1999/xlink")throw fail();
        }else if(name==="style"){
          if(!safeStyle(value))throw fail();
        }else if((!geometry.has(name)&&!presentation.has(name))||!safeValue(value)){
          throw fail();
        }
      }
    }
    // Use a finite view box and cap the SVG decode area before rasterizing.
    const box=(root.getAttribute("viewBox")||"").trim().split(/[ ,]+/).map(Number);
    const fallback=[0,0,parseFloat(root.getAttribute("width"))||24,parseFloat(root.getAttribute("height"))||24];
    const bounds=root.hasAttribute("viewBox")?box:fallback;
    if(bounds.length!==4||!bounds.every(number=>Number.isFinite(number)&&Math.abs(number)<=1000000)||bounds[2]<.001||bounds[3]<.001)throw fail();
    const scale=128/Math.max(bounds[2],bounds[3]);
    root.setAttribute("viewBox",bounds.join(" "));
    root.setAttribute("width",String(Math.max(1,Math.round(bounds[2]*scale))));
    root.setAttribute("height",String(Math.max(1,Math.round(bounds[3]*scale))));
    return new Blob([new XMLSerializer().serializeToString(root)],{type:"image/svg+xml"});
  }
  function dataURL(blob) {
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result);
      reader.onerror=()=>reject(new Error("Could not read the component image."));
      reader.readAsDataURL(blob);
    });
  }
  async function rasterizeSvg(file) {
    const source=cleanSvg(await file.text()),url=URL.createObjectURL(source);
    try{
      const img=new Image();
      await new Promise((resolve,reject)=>{
        img.onload=resolve;img.onerror=()=>reject(fail());img.src=url;
      });
      if(![img.naturalWidth,img.naturalHeight].every(value=>Number.isInteger(value)&&value>=1&&value<=128))throw fail();
      const canvas=document.createElement("canvas");
      canvas.width=img.naturalWidth;canvas.height=img.naturalHeight;
      canvas.getContext("2d").drawImage(img,0,0);
      return canvas.toDataURL("image/png");
    }finally{URL.revokeObjectURL(url);}
  }
  async function prepare(file) {
    const extension=file.name.split(".").pop().toLowerCase();
    const type=formats[extension]||file.type;
    if(!Object.values(formats).includes(type))throw new Error("Choose an SVG, PNG, JPEG or WebP image.");
    if(file.size===0||file.size>192*1024)throw new Error("Component images must be between 1 byte and 192 KiB.");
    if(type===formats.svg)return rasterizeSvg(file);
    return dataURL(new Blob([file],{type}));
  }
  return {prepare};
})();
