#!/usr/bin/env node
/**
 * Deterministic TypeScript AST Shape, UI-Props, Zod Schema & Micro-Helper Extractor.
 * Invoked by `tools/audit/shape_clones.py`:
 *   node tools/audit/ts_shape_extractor.mjs <repo_root> <target_dir> [ts_module_dir]
 */
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const EXCLUDE_DIRS = new Set([
  "node_modules",
  ".next",
  "dist",
  "build",
  "coverage",
  ".git",
  ".edge",
  ".archive",
  ".scratch",
  "scratch",
  "__pycache__",
]);

const BUILTIN_GLOBALS = new Set([
  "Object",
  "Array",
  "Math",
  "Number",
  "String",
  "Boolean",
  "Date",
  "Set",
  "Map",
  "JSON",
  "Promise",
  "RegExp",
  "Error",
  "parseInt",
  "parseFloat",
]);

const EXT_CANDIDATES = [".ts", ".tsx", ".mts", ".cts", "/index.ts", "/index.tsx"];

function resolveTypeScript(repoRoot, targetDir, tsModuleDir) {
  const require = createRequire(import.meta.url);
  const candidates = [];
  if (tsModuleDir) candidates.push(path.join(tsModuleDir, "node_modules", "typescript"));
  candidates.push(path.join(repoRoot, "node_modules", "typescript"));
  candidates.push(path.join(targetDir, "node_modules", "typescript"));

  for (const cand of candidates) {
    if (fs.existsSync(cand)) {
      return require(cand);
    }
  }
  throw new Error(`TypeScript package not found in: ${candidates.join(", ")}`);
}

function isExcludedTestFile(relPath) {
  const norm = relPath.replace(/\\/g, "/");
  const name = path.posix.basename(norm);
  return (
    name.includes(".test.") ||
    name.includes(".spec.") ||
    name.includes("_test.") ||
    norm.startsWith("tests/") ||
    norm.startsWith("__tests__/") ||
    norm.includes("/tests/") ||
    norm.includes("/__tests__/")
  );
}

function walkTsFiles(targetPath, repoRoot, includeTests, out = []) {
  const stat = fs.statSync(targetPath);
  if (stat.isFile()) {
    const name = path.basename(targetPath);
    if ((name.endsWith(".ts") || name.endsWith(".tsx")) && !name.endsWith(".d.ts")) {
      out.push(targetPath);
    }
    return out;
  }

  for (const entry of fs.readdirSync(targetPath, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (EXCLUDE_DIRS.has(entry.name) || entry.name.startsWith(".")) continue;
      walkTsFiles(path.join(targetPath, entry.name), repoRoot, includeTests, out);
      continue;
    }
    const name = entry.name;
    if ((!name.endsWith(".ts") && !name.endsWith(".tsx")) || name.endsWith(".d.ts")) continue;
    const full = path.join(targetPath, name);
    const rel = path.relative(repoRoot, full).replace(/\\/g, "/");
    if (!includeTests && isExcludedTestFile(rel)) continue;
    out.push(full);
  }
  return out;
}

function getLine(sf, pos) {
  return sf.getLineAndCharacterOfPosition(pos).line + 1;
}

function propNameText(ts, nameNode) {
  if (!nameNode) return null;
  if (ts.isIdentifier(nameNode) || ts.isStringLiteral(nameNode) || ts.isNumericLiteral(nameNode)) {
    return nameNode.text;
  }
  return null;
}

function simplifyType(typeNode, sf) {
  if (!typeNode) return "unknown";
  const raw = typeNode.getText(sf).replace(/\s+/g, " ").trim();
  return raw.length > 60 ? raw.slice(0, 60) : raw;
}

function extractMembersFromTypeNode(ts, typeNode, sf, fields) {
  if (!typeNode) return;
  if (ts.isTypeLiteralNode(typeNode)) {
    for (const member of typeNode.members) {
      if (ts.isPropertySignature(member) || ts.isMethodSignature(member)) {
        const key = propNameText(ts, member.name);
        if (key) fields[key] = simplifyType(member.type, sf);
      }
    }
  } else if (ts.isIntersectionTypeNode(typeNode)) {
    for (const sub of typeNode.types) {
      extractMembersFromTypeNode(ts, sub, sf, fields);
    }
  } else if (ts.isParenthesizedTypeNode(typeNode)) {
    extractMembersFromTypeNode(ts, typeNode.type, sf, fields);
  }
}

function isZodObjectCall(ts, node) {
  if (!ts.isCallExpression(node)) return false;
  const expr = node.expression;
  if (!ts.isPropertyAccessExpression(expr) || expr.name.text !== "object") return false;
  if (node.arguments.length < 1 || !ts.isObjectLiteralExpression(node.arguments[0])) return false;
  const objText = expr.expression.getText();
  return objText === "z" || objText.endsWith(".z");
}

function resolveZodName(ts, node, sf) {
  let curr = node.parent;
  let hops = 0;
  while (curr && hops < 6) {
    if (ts.isVariableDeclaration(curr) && ts.isIdentifier(curr.name)) {
      return curr.name.text;
    }
    if (ts.isPropertyAssignment(curr)) {
      const key = propNameText(ts, curr.name);
      if (key && key !== "schema") return key;
      if (curr.parent && ts.isObjectLiteralExpression(curr.parent)) {
        for (const prop of curr.parent.properties) {
          if (
            ts.isPropertyAssignment(prop) &&
            propNameText(ts, prop.name) === "name" &&
            ts.isStringLiteral(prop.initializer)
          ) {
            return `${prop.initializer.text}.schema`;
          }
        }
      }
    }
    curr = curr.parent;
    hops++;
  }
  return `anon_z_object_L${getLine(sf, node.getStart(sf))}`;
}

function collectParamNames(ts, params) {
  const names = new Set();
  const visitPattern = (node) => {
    if (!node) return;
    if (ts.isIdentifier(node)) {
      names.add(node.text);
      return;
    }
    if (ts.isObjectBindingPattern(node) || ts.isArrayBindingPattern(node)) {
      for (const el of node.elements) {
        if (ts.isBindingElement(el)) visitPattern(el.name);
      }
    }
  };
  for (const p of params) visitPattern(p.name);
  return names;
}

function hasExportAndAsyncModifiers(ts, node) {
  const mods = ts.canHaveModifiers(node) ? ts.getModifiers(node) : undefined;
  if (!mods) return false;
  let hasExport = false;
  let hasAsync = false;
  for (const m of mods) {
    if (m.kind === ts.SyntaxKind.ExportKeyword) hasExport = true;
    if (m.kind === ts.SyntaxKind.AsyncKeyword) hasAsync = true;
  }
  return hasExport && hasAsync;
}

function isThinActionShell(ts, node, relPath, fnName) {
  if (!fnName.endsWith("Action")) return false;
  const norm = relPath.replace(/\\/g, "/");
  if (!norm.startsWith("src/actions/") && !norm.includes("/src/actions/")) return false;
  return ts.isFunctionDeclaration(node) && hasExportAndAsyncModifiers(ts, node);
}

function extractNormalizedShingles(ts, bodyNode, sf, paramNames) {
  const tokens = [];

  function visit(n) {
    if (ts.isTypeNode(n)) {
      tokens.push("$TYPE");
      return;
    }
    if (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) {
      tokens.push("$STR");
      return;
    }
    if (ts.isNumericLiteral(n)) {
      tokens.push("$NUM");
      return;
    }
    if (ts.isIdentifier(n)) {
      const parent = n.parent;
      // Preserve property names on PropertyAccessExpression (e.g. .find, .createPhoneBooking)
      if (parent && ts.isPropertyAccessExpression(parent) && parent.name === n) {
        tokens.push(`.${n.text}`);
        return;
      }
      // Preserve callee names on CallExpression when not a parameter
      if (parent && ts.isCallExpression(parent) && parent.expression === n && !paramNames.has(n.text)) {
        tokens.push(`call:${n.text}`);
        return;
      }
      if (BUILTIN_GLOBALS.has(n.text)) {
        tokens.push(n.text);
        return;
      }
      tokens.push("$ID");
      return;
    }
    if (n.getChildCount(sf) === 0) {
      tokens.push(ts.SyntaxKind[n.kind]);
      return;
    }
    n.forEachChild(visit);
  }

  visit(bodyNode);
  const shingles = new Set();
  for (let i = 0; i <= tokens.length - 3; i++) {
    shingles.add(`${tokens[i]}|${tokens[i + 1]}|${tokens[i + 2]}`);
  }
  return { tokenCount: tokens.length, shingles: [...shingles].sort() };
}

function resolveRelativeImport(specifier, fromFile, repoRoot) {
  if (!specifier || (!specifier.startsWith("./") && !specifier.startsWith("../"))) {
    return null;
  }
  const base = path.resolve(path.dirname(fromFile), specifier);
  if (fs.existsSync(base) && fs.statSync(base).isFile()) {
    return path.relative(repoRoot, base).replace(/\\/g, "/");
  }
  for (const ext of EXT_CANDIDATES) {
    const candidate = `${base}${ext}`;
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return path.relative(repoRoot, candidate).replace(/\\/g, "/");
    }
  }
  return path.relative(repoRoot, base).replace(/\\/g, "/");
}

function extractFileShapes(ts, file, repoRoot, items) {
  const rel = path.relative(repoRoot, file).replace(/\\/g, "/");
  const code = fs.readFileSync(file, "utf8");
  const sf = ts.createSourceFile(
    file,
    code,
    ts.ScriptTarget.Latest,
    true,
    file.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  );
  const imports = new Set();

  function addImport(specifier) {
    const resolved = resolveRelativeImport(specifier, file, repoRoot);
    if (resolved) imports.add(resolved);
  }

  function recordShape(kind, name, node, fields) {
    if (Object.keys(fields).length < 3) return;
    items.push({
      kind,
      name,
      file: rel,
      line: getLine(sf, node.getStart(sf)),
      endLine: getLine(sf, node.getEnd()),
      fields,
    });
  }

  function recordMicroHelper(fnName, node, fnNode, fnBody) {
    if (rel.endsWith(".tsx") && /^[A-Z]/.test(fnName)) return;
    if (isThinActionShell(ts, node, rel, fnName)) return;
    const startLine = getLine(sf, node.getStart(sf));
    const endLine = getLine(sf, node.getEnd());
    const lineCount = endLine - startLine + 1;
    if (lineCount < 3 || lineCount > 28) return;
    const paramNames = collectParamNames(ts, fnNode.parameters || []);
    const { tokenCount, shingles } = extractNormalizedShingles(ts, fnBody, sf, paramNames);
    if (shingles.length < 6 || tokenCount < 12) return;
    items.push({
      kind: "MICRO_HELPER",
      name: fnName,
      file: rel,
      line: startLine,
      endLine,
      tokenCount,
      shingles,
    });
  }

  function visit(node) {
    if (
      (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) &&
      node.moduleSpecifier &&
      ts.isStringLiteral(node.moduleSpecifier)
    ) {
      addImport(node.moduleSpecifier.text);
    }

    if (ts.isInterfaceDeclaration(node)) {
      const fields = {};
      for (const m of node.members) {
        if (ts.isPropertySignature(m) || ts.isMethodSignature(m)) {
          const key = propNameText(ts, m.name);
          if (key) fields[key] = simplifyType(m.type, sf);
        }
      }
      const name = node.name.text;
      recordShape(name.endsWith("Props") ? "UI_PROPS" : "DOMAIN_TYPE", name, node, fields);
    }

    if (ts.isTypeAliasDeclaration(node)) {
      const fields = {};
      extractMembersFromTypeNode(ts, node.type, sf, fields);
      const name = node.name.text;
      recordShape(name.endsWith("Props") ? "UI_PROPS" : "DOMAIN_TYPE", name, node, fields);
    }

    if (
      (ts.isFunctionDeclaration(node) || ts.isArrowFunction(node)) &&
      rel.endsWith(".tsx") &&
      node.parameters.length === 1 &&
      node.parameters[0].type &&
      ts.isTypeLiteralNode(node.parameters[0].type)
    ) {
      let compName = null;
      if (ts.isFunctionDeclaration(node) && node.name && /^[A-Z]/.test(node.name.text)) {
        compName = `${node.name.text}(inlineProps)`;
      } else if (
        ts.isArrowFunction(node) &&
        node.parent &&
        ts.isVariableDeclaration(node.parent) &&
        ts.isIdentifier(node.parent.name) &&
        /^[A-Z]/.test(node.parent.name.text)
      ) {
        compName = `${node.parent.name.text}(inlineProps)`;
      }
      if (compName) {
        const fields = {};
        extractMembersFromTypeNode(ts, node.parameters[0].type, sf, fields);
        recordShape("UI_PROPS", compName, node, fields);
      }
    }

    if (isZodObjectCall(ts, node)) {
      const objLit = node.arguments[0];
      const fields = {};
      for (const p of objLit.properties) {
        if (ts.isPropertyAssignment(p) || ts.isShorthandPropertyAssignment(p)) {
          const key = propNameText(ts, p.name);
          if (key) {
            fields[key] = ts.isPropertyAssignment(p)
              ? p.initializer.getText(sf).replace(/\s+/g, " ").trim().slice(0, 60)
              : "shorthand";
          }
        }
      }
      recordShape("ZOD_SCHEMA", resolveZodName(ts, node, sf), node, fields);
    }

    if (ts.isFunctionDeclaration(node) && node.name && node.body) {
      recordMicroHelper(node.name.text, node, node, node.body);
    } else if (
      ts.isVariableDeclaration(node) &&
      ts.isIdentifier(node.name) &&
      node.initializer &&
      (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer)) &&
      node.initializer.body &&
      ts.isBlock(node.initializer.body)
    ) {
      recordMicroHelper(node.name.text, node, node.initializer, node.initializer.body);
    }

    ts.forEachChild(node, visit);
  }

  visit(sf);
  return { path: rel, imports: [...imports].sort() };
}

function main() {
  const repoRoot = path.resolve(process.argv[2] || process.cwd());
  const targetDir = path.resolve(process.argv[3] || repoRoot);
  const tsModuleDir = process.argv[4] ? path.resolve(process.argv[4]) : "";
  const includeTests = process.env.EDGE_SHAPE_INCLUDE_TESTS === "1";

  const ts = resolveTypeScript(repoRoot, targetDir, tsModuleDir);
  const files = walkTsFiles(targetDir, repoRoot, includeTests);
  const fileRecords = [];
  const items = [];

  for (const file of files) {
    fileRecords.push(extractFileShapes(ts, file, repoRoot, items));
  }

  process.stdout.write(JSON.stringify({ files: fileRecords, items }));
}

main();
