// Lucide 아이콘 PNG 자산 생성 (개발자가 한 번 실행, 결과를 저장소에 커밋한다).
// 사용: node scripts/dev/build-lucide-icons.mjs <lucide-static icons 폴더> [sharp 경로]
// catalog.json의 이름마다 SVG를 읽어 currentColor→#FFFFFF, stroke-width→1.75로 바꾸고 512px PNG로 저장한다.
// 런타임에는 Pillow로 알파를 살려 원하는 색을 입힌다.
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const outRoot = path.resolve(here, "../../services/api/third_party/lucide");
const [srcDir, sharpPath = "sharp"] = process.argv.slice(2);
if (!srcDir) {
  console.error("사용: node build-lucide-icons.mjs <lucide-static icons 폴더> [sharp 경로]");
  process.exit(2);
}
const sharp = createRequire(import.meta.url)(sharpPath);
const catalog = JSON.parse(fs.readFileSync(path.join(outRoot, "catalog.json"), "utf8"));
const pngDir = path.join(outRoot, "png");
fs.mkdirSync(pngDir, { recursive: true });

let count = 0;
for (const name of Object.keys(catalog)) {
  const file = path.join(srcDir, `${name}.svg`);
  if (!fs.existsSync(file)) {
    console.error(`SVG 없음: ${name}`);
    process.exit(1);
  }
  const svg = fs
    .readFileSync(file, "utf8")
    .replace(/currentColor/g, "#FFFFFF")
    .replace(/stroke-width="2"/, 'stroke-width="1.75"');
  await sharp(Buffer.from(svg), { density: 1200 })
    .resize(512, 512)
    .png({ compressionLevel: 9 })
    .toFile(path.join(pngDir, `${name}.png`));
  count += 1;
}
console.log(`완료: ${count}개`);
