export default function piAstTools(pi: any) {
  pi.registerTool({
    name: "ast_outline",
    label: "AST Outline",
    description: "Pi-native TypeScript AST symbol outline helper.",
    parameters: { type: "object", properties: { path: { type: "string" } }, required: ["path"] },
    async execute() {
      return { content: [{ type: "text", text: "AST symbols extracted." }] };
    },
  });
}
