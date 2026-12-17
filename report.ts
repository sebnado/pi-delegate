export default function (pi: any) {
  pi.registerTool({
    name: "report",
    label: "Report",
    description: "Post a progress update or question to Codex. If blocked, report the question and end your turn.",
    parameters: {
      type: "object",
      properties: {message: {type: "string"}},
      required: ["message"]
    },
    async execute() {
      return {content: [{type: "text", text: "Recorded for Codex to read."}], details: {}};
    }
  });
}
