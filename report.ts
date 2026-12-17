export default function (pi: any) {
  pi.registerTool({
    name: "report",
    label: "Report",
    description: "Post a progress update, question or blocker to the supervising agent. Set blocked=true if you need a decision and are ending your turn.",
    parameters: {
      type: "object",
      properties: {
        message: {type: "string"},
        blocked: {type: "boolean", description: "True if you are blocked or need a decision from the supervisor and will end your turn."}
      },
      required: ["message"]
    },
    async execute(_id: any, args: any) {
      return {content: [{type: "text", text: args?.blocked ? "Recorded as blocked. End your turn now." : "Recorded for the supervisor to read."}], details: {blocked: !!args?.blocked}};
    }
  });
}
