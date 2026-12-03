import { dirname, relative, resolve } from "node:path";
// TypeScript 7's compiler API lives under typescript/unstable and parses through the tsc server.
// The async client is the one that runs under Bun; the sync client needs Node's stream internals.
import { API } from "typescript/unstable/async";
import { SyntaxKind, type Node } from "typescript/unstable/ast";
import { isCallExpression, isExportDeclaration, isImportDeclaration, isStringLiteral } from "typescript/unstable/ast/is";

const root = resolve(import.meta.dir, "..");
const repository = resolve(root, "src/repository");
const publicFiles = new Set(["repository.ts", "model.ts"].map(file => resolve(repository, file)));
const graph = new Map<string, string[]>();
const errors: string[] = [];
const name = (file: string) => relative(root, file);

const api = new API({ cwd: root });
try {
  const snapshot = await api.updateSnapshot({ openProjects: [resolve(root, "tsconfig.json")] });
  const project = snapshot.getProject(resolve(root, "tsconfig.json"));
  if (!project) throw new Error("tsconfig.json did not load as a project");
  for await (const path of new Bun.Glob("src/**/*.ts").scan({ cwd: root })) {
    const file = resolve(root, path);
    const source = await project.program.getSourceFile(file);
    if (!source) throw new Error(`${name(file)} is not part of the tsconfig.json program`);
    const imports: string[] = [];
    function visit(node: Node): undefined {
      const specifier = isImportDeclaration(node) || isExportDeclaration(node) ? node.moduleSpecifier
        : isCallExpression(node) && node.expression.kind === SyntaxKind.ImportKeyword ? node.arguments[0] : undefined;
      if (specifier && isStringLiteral(specifier) && specifier.text.startsWith(".")) {
        const target = resolve(dirname(file), specifier.text.replace(/\.ts$/, "") + ".ts");
        imports.push(target);
        if (dirname(file) !== repository && dirname(target) === repository && !publicFiles.has(target)) {
          errors.push(`${name(file)} imports repository implementation ${name(target)}`);
        }
      }
      node.forEachChild(visit);
    }
    visit(source);
    graph.set(file, imports);
  }
} finally {
  await api.close();
}

const visited = new Set<string>();
function check(file: string, stack: string[]) {
  if (stack.includes(file)) {
    errors.push(`Import cycle: ${[...stack.slice(stack.indexOf(file)), file].map(name).join(" -> ")}`);
    return;
  }
  if (visited.has(file)) return;
  visited.add(file);
  for (const target of graph.get(file) ?? []) {
    if (!graph.has(target)) errors.push(`${name(file)} imports missing module ${name(target)}`);
    else check(target, [...stack, file]);
  }
}
for (const file of graph.keys()) check(file, []);
if (errors.length) throw new Error(errors.join("\n"));
process.stdout.write(`Checked ${graph.size} modules: repository imports use its public interface; no missing modules or import cycles.\n`);
