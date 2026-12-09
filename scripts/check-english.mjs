#!/usr/bin/env node
// Everything in the Soren repositories is written in English, except the i18n
// translations (pt-BR and en). This is the team gate for that rule (#137), and
// it works in all three repos: site, backend and supabase.
//
//   node scripts/check-english.mjs              # only the lines a change adds
//   node scripts/check-english.mjs --all        # the whole tree (baseline)
//   node scripts/check-english.mjs --base HEAD~1
//   node scripts/check-english.mjs --all --quiet  # just the number
//   node scripts/check-english.mjs --repo ../backend --all
//
// It fails on Portuguese in comments, documentation, string literals,
// identifiers and in file, folder or route names. A line can opt out with the
// marker `english-ok`. Historic records (ADR, backlog) and translation data are
// skipped; their paths are still checked.

import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { basename, extname, join, relative, sep } from "node:path";
import { pathToFileURL } from "node:url";

const SKIP_DIRS = new Set([
  ".git", "node_modules", ".next", "dist", "build", "__pycache__", ".venv", "venv",
  ".turbo", ".mypy_cache", ".pytest_cache", ".ruff_cache", "coverage", ".idea",
  "vendor", "target", ".pnpm-store", ".cache", "public",
]);

const SKIP_FILES = new Set([
  "package-lock.json", "pnpm-lock.yaml", "uv.lock", "poetry.lock", "yarn.lock",
]);

/** Historic records: neither the text nor the name is rewritten. */
const ALLOW_ALL = [
  /(^|\/)docs\/adr\//,
  /(^|\/)docs\/backlog\//,
];

/** Translation data: the text is data, but the file name is still code. */
const SKIP_TEXT = [
  /(^|\/)src\/modules\/i18n\/messages\//, // the site translations
  /(^|\/)scripts\/check-english\.mjs$/, // this file's data IS Portuguese: the word lists
  /(^|\/)supabase\/.*\/i18n\//,
  /(^|\/)migrations\/.*i18n/,
  /(^|\/)supabase\/migrations\//, // seeded translations, kept by data decision
];

const CODE = new Set([".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".py", ".sql", ".sh", ".bash", ".css", ".yml", ".yaml", ".json", ".toml"]);
const PROSE = new Set([".md", ".mdx", ".txt"]);

/** Portuguese words that cannot appear in an English name: a file, folder,
 * route or identifier built from one of these is Portuguese. */
export const NAME_WORDS = new Set(`
  configuracao configuracoes configurar avaliacao avaliacoes avaliar relatorio relatorios
  usuario usuarios senha senhas diagnostico diagnosticos diagnostica evidencia evidencias
  organizacao organizacoes integracao integracoes incidente incidentes execucao execucoes
  notificacao notificacoes pagamento pagamentos assinatura assinaturas cobranca cobrancas
  fatura faturas entrega entregas suporte ajuda inicio comecar entrar sair cadastro cadastrar
  recuperar redefinir confirmar confirmacao verificacao autenticacao autorizacao permissao
  permissoes modelo modelos padrao padroes resumo detalhe detalhes listagem pesquisa busca
  filtro filtros etapa etapas fluxo fluxos painel paineis tabela tabelas grafico graficos
  serie series amostra amostras limite limites alerta alertas falha falhas erro erros traco
  tracos duracao duracoes latencia latencias servico servicos funcao funcoes arquivo arquivos
  pasta pastas nome nomes valor valores hora horas tempo tempos grupo grupos loja lojas
  cliente clientes produto produtos pedido pedidos orcamento orcamentos demonstracao
  demonstracoes contato contatos mensagem mensagens telefone telefones endereco enderecos
  cidade estado pais empresa empresas equipe equipes membro membros convite convites acesso
  acessos seguranca privacidade termos politica politicas ajustes salvar cancelar excluir
  editar criar novo nova novos novas todos todas ativo ativa inativo inativa pendente
  pendentes concluido concluida aberto aberta fechado fechada resolvido resolvida critico
  critica alto alta medio baixa falhou executando aguardando publicado publicada
  inconclusivo inconclusiva numero numeros codigo codigos descricao descricoes titulo
  titulos texto textos imagem imagens pagina paginas sistema sistemas processo processos
  tarefa tarefas projeto projetos trabalho trabalhos exemplo exemplos teste testes resultado
  resultados relacao relacoes opcao opcoes campo campos botao botoes janela janelas aviso
  avisos sucesso fracasso legenda lote fila filas remetente destinatario conector
  sincronizacao cota provedor diario semanal mensal renomeacao exclusao inclusao
  alteracao alteracoes criacao leitura escrita dono membro segundo fator apaga apagar le
  leem ler escreve gravam gravacao migracao migracoes verificador simular simule conferir
  teste testes politica politicas guia pendencias regras conectores segredos alertas
  capacidade restauracao
`.split(/\s+/).filter(Boolean));

/** Portuguese function words: one is enough to tell prose is not English. */
const STRONG = new Set(`
  que para não nao com uma dos das pelo pela pelos pelas quando sempre nunca então entao
  também tambem porque são sao está estao estão foram mais sem até ate só todo toda todos
  todas outro outra outros outras onde quem qual quais seu sua seus suas isso isto este
  esta estes estas esse essa esses essas agora ainda depois antes sobre pode podem deve
  devem precisa precisam tem têm você voce vocês voces nós eles elas ficam fica fazer será
  sera vão vao
`.split(/\s+/).filter(Boolean));

/** Words that also exist in English: three of them together are Portuguese. */
const WEAK = new Set(`
  como cada aqui hoje nada tudo bem mal usa usam vai ser nos por de do da em no na um uma
  as os se ao é ou o a
`.split(/\s+/).filter(Boolean));

const ACCENT = /[ãõçáéíóúâêôàÃÕÇÁÉÍÓÚÂÊÔÀ]/;

function historic(path) {
  return ALLOW_ALL.some((skip) => skip.test(path));
}

function checkable(path) {
  const ext = extname(path).toLowerCase();
  return (CODE.has(ext) || PROSE.has(ext)) && !SKIP_FILES.has(basename(path))
    && !historic(path) && !SKIP_TEXT.some((skip) => skip.test(path));
}

/** Split a name into words: `getIncidentReport` → get, incident, report. */
function nameWords(name) {
  return name
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .split(/[-_.\s/\\[\]{}()<>]+/)
    .filter(Boolean)
    .map((word) => word.toLowerCase());
}

/** A path, folder or route name built from Portuguese words. */
export function looksPortuguesePath(path) {
  return nameWords(path).some((word) => NAME_WORDS.has(word));
}

/** An identifier built from Portuguese words: `test_erro_de_autenticacao`. */
export function looksPortugueseName(name) {
  return nameWords(name).some((word) => NAME_WORDS.has(word));
}

/** The text a person reads or comments, per language. */
export function textOf(line, ext = ".ts") {
  const out = [];
  if (PROSE.has(ext)) return line;
  if (["#", "//", "--", "*", "/*"].some((mark) => line.trimStart().startsWith(mark)) || /^\s*\*(.*)$/.test(line)) {
    out.push(line);
  }
  for (const match of line.matchAll(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`/g)) out.push(match[0]);
  if (ext === ".py") {
    // Python comments and docstrings.
    const hash = line.indexOf("#");
    if (hash >= 0 && !/["'`]/.test(line.slice(0, hash))) out.push(line.slice(hash));
    for (const match of line.matchAll(/"""([\s\S]*?)"""|'''([\s\S]*?)'''/g)) out.push(match[1] ?? match[2] ?? "");
  }
  if (ext === ".sql") {
    const dashes = line.indexOf("--");
    if (dashes >= 0) out.push(line.slice(dashes));
    for (const match of line.matchAll(/\/\*([\s\S]*?)\*\//g)) out.push(match[1]);
  }
  return out.join(" ");
}

/** Portuguese prose in one line of comment, documentation or text? */
export function looksPortuguese(line, ext = ".ts") {
  if (line.includes("english-ok")) return false;
  const text = textOf(line, ext);
  if (!text.trim()) return false;
  if (ACCENT.test(text)) return true;
  // A link is not prose: strip it so its host does not count as words.
  const words = text.replace(/https?:\/\/\S+/g, " ").toLowerCase().match(/[a-zà-ÿ]+/g) ?? [];
  const strong = new Set(words.filter((word) => STRONG.has(word))).size;
  const weak = new Set(words.filter((word) => WEAK.has(word))).size;
  // Two Portuguese domain words ("relatório", "incidente") never happen in
  // English prose, because the English ones are report and incident.
  const domain = new Set(words.filter((word) => NAME_WORDS.has(word))).size;
  // Prose borrows English words like "a", "no" and "as" all the time, so a
  // document needs two unmistakable words; a comment or a string needs one.
  if (PROSE.has(ext)) return strong >= 2 || domain >= 2;
  return strong >= 1 || weak >= 3 || domain >= 2;
}

/** The identifier a line declares, if any: `def name`, `const name`, `class Name`. */
export function declaredName(line) {
  const match = /\b(?:def|class|const|let|var|function|interface|type|enum|struct|func)\s+([A-Za-z_][A-Za-z0-9_]*)/.exec(line);
  return match ? match[1] : null;
}

/** Added lines of a unified diff, as { path, line, text }. */
function addedLines(diff) {
  const result = [];
  let path = null;
  let next = 0;
  for (const raw of diff.split("\n")) {
    if (raw.startsWith("+++ ")) {
      const name = raw.slice(4).trim();
      path = name === "/dev/null" ? null : name.replace(/^b\//, "");
      continue;
    }
    const hunk = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw);
    if (hunk) {
      next = Number(hunk[1]);
      continue;
    }
    if (path === null) continue;
    if (raw.startsWith("+")) {
      result.push({ path, line: next, text: raw.slice(1) });
      next += 1;
    } else if (raw.startsWith(" ")) {
      next += 1;
    }
  }
  return result;
}

/** New and renamed paths of a change, which is where a Portuguese name enters. */
function addedPaths(repo, base) {
  const out = execFileSync("git", ["-C", repo, "diff", "--name-status", "--diff-filter=AR", `${base}...HEAD`], {
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
  return out
    .split("\n")
    .filter(Boolean)
    .map((row) => {
      const [status, ...rest] = row.split("\t");
      return status.startsWith("R") ? rest[1] : rest[0];
    })
    .filter(Boolean);
}

function walk(repo, at = "") {
  const out = [];
  for (const entry of readdirSync(join(repo, at), { withFileTypes: true })) {
    const path = at ? join(at, entry.name) : entry.name;
    if (entry.isDirectory()) {
      if (SKIP_DIRS.has(entry.name)) continue;
      out.push(...walk(repo, path));
    } else if (!SKIP_FILES.has(entry.name)) {
      out.push(path.split(sep).join("/"));
    }
  }
  return out;
}

function allLines(repo) {
  const result = [];
  for (const path of walk(repo)) {
    if (!checkable(path)) continue;
    const full = join(repo, path);
    let text;
    try {
      if (statSync(full).size > 2 * 1024 * 1024) continue;
      text = readFileSync(full, "utf8");
    } catch {
      continue;
    }
    text.split("\n").forEach((line, at) => result.push({ path, line: at + 1, text: line }));
  }
  return result;
}

function baseRef() {
  return process.env.BASE_REF || "origin/main";
}

function main() {
  const args = process.argv.slice(2);
  const all = args.includes("--all");
  const quiet = args.includes("--quiet");
  const repoAt = args.indexOf("--repo");
  const repo = repoAt >= 0 ? args[repoAt + 1] : process.cwd();
  const baseAt = args.indexOf("--base");
  const base = baseAt >= 0 ? args[baseAt + 1] : baseRef();

  let lines;
  let paths;
  if (all) {
    lines = allLines(repo);
    paths = walk(repo);
  } else {
    if (!existsSync(join(repo, ".git"))) {
      console.error(`check-english: ${repo} is not a git repository; use --all to scan the tree.`);
      process.exit(2);
    }
    try {
      const diff = execFileSync("git", ["-C", repo, "diff", "--unified=0", `${base}...HEAD`], {
        encoding: "utf8",
        maxBuffer: 64 * 1024 * 1024,
      });
      lines = addedLines(diff);
      paths = addedPaths(repo, base);
    } catch {
      console.error(`check-english: cannot read the diff against ${base}; use --all to scan the tree.`);
      process.exit(2);
    }
  }

  const offending = [];
  for (const path of paths) {
    if (!historic(path) && looksPortuguesePath(path)) offending.push({ path, line: "-", text: `Portuguese in the path: ${path}` });
  }
  for (const entry of lines) {
    if (!checkable(entry.path)) continue;
    const ext = extname(entry.path).toLowerCase();
    const declared = declaredName(entry.text);
    // A line that opts out owns its content, including a name it only shows.
    if (declared && !entry.text.includes("english-ok") && looksPortugueseName(declared)) {
      offending.push({ path: entry.path, line: entry.line, text: `Portuguese identifier: ${declared}` });
      continue;
    }
    if (looksPortuguese(entry.text, ext)) offending.push(entry);
  }

  if (quiet) {
    console.log(offending.length);
    process.exit(offending.length === 0 ? 0 : 1);
  }

  if (offending.length === 0) {
    console.log("check-english: ok, no Portuguese outside the translation files.");
    process.exit(0);
  }

  const files = new Set(offending.map((entry) => entry.path));
  console.error(`check-english: ${offending.length} finding(s) in ${files.size} file(s) are not English.`);
  console.error("Write comments, test names, identifiers, file names and documentation in English,");
  console.error("or add `english-ok` to the line.\n");
  for (const entry of offending.slice(0, 40)) {
    console.error(`  ${entry.path}:${entry.line}: ${entry.text.trim().slice(0, 100)}`);
  }
  if (offending.length > 40) console.error(`  ... and ${offending.length - 40} more`);
  process.exit(1);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) main();

// The site runs this from the repo root; the other two repos copy the file.
export const USAGE = relative(process.cwd(), process.argv[1] ?? "");
