"""The same read-only visual clues for solo, table, phones and the spectator TV."""
SCRIPT = r"""
function isVisualRound(q) {
  return ["Time Shuffle", "Turn Tracker", "Link Three"].indexOf(q.category) !== -1;
}
function quizClue(q, television) {
  const text = String(q.question || "");
  const props = {class: "qtext", tabindex: "-1", "aria-label": text};
  const tag = television ? "h1" : "h2";
  const timeline = q.category === "Time Shuffle", route = q.category === "Turn Tracker";
  const fields = text.split(" · "), title = fields.shift();
  const normal = q.type === "true_false" || q.style || text.indexOf("True or false:") !== -1;
  if (normal || !fields.length || !isVisualRound(q)) {
    if (television) props.class += text.length > 150 ? " long" : text.length > 80 ? " mid-length" : "";
    return h(tag, props, text);
  }
  const accent = timeline ? "#F5C451" : route ? "#32CFDB" : "#7EE0A2";
  const arrows = {Left: "↶ Left", Right: "↷ Right", "About-face": "↺ 180°"};
  const label = timeline ? "⏱ " : route ? "🧭 " : "🔗 ";
  const tiles = fields.map((value, i) => h("span", {
    text: route && i ? arrows[value] || value : value,
    style: {display: "inline-block", padding: ".18em .44em", borderRadius: ".4em",
      backgroundColor: accent, color: "#102128", overflowWrap: "anywhere", fontWeight: "750"}
  }));
  if (television) props.class += timeline ? " long" : " mid-length";
  // Existing choices already show all four events. Typed rooms need the full set.
  const choices = q.options || [];
  const repeat = timeline && fields.every((s) => choices.indexOf(s) !== -1);
  return h(tag, props, h("span", {text: label + title}),
    repeat ? null : h("span", {style: {display: "flex", flexWrap: "wrap", gap: ".35em",
      marginTop: ".45em", fontSize: route ? ".66em" : ".78em", lineHeight: "1.3"}}, tiles));
}
"""
