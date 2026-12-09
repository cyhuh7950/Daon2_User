// 공용 패키지(@daon2-user/ui)가 가진 공개 파일(설명서 사본)을 웹 public 폴더로 복사한다.
// Next는 apps/web/public만 정적 파일로 내보내므로 dev·build 전에 실행한다. 복사본은 Git에 넣지 않는다.
import { cpSync, existsSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const source = path.dirname(fileURLToPath(import.meta.resolve("@daon2-user/ui/manual/manifest.json")));
const target = fileURLToPath(new URL("../public/manual", import.meta.url));

if (!existsSync(path.join(source, "manifest.json"))) throw new Error("UI_MANUAL_MISSING");
rmSync(target, { recursive: true, force: true });
cpSync(source, target, { recursive: true });
console.log(`manual synced: ${path.relative(process.cwd(), target)}`);
