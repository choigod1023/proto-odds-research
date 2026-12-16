import test from "node:test";
import assert from "node:assert/strict";
import { predictionForGame, predictionStrengthLabel } from "./game-prediction.js";

const option = (selection, odds, probability, market = "승패") => ({
  "선택": selection, "배당": odds, "시장확률": probability, market,
});

test("시장 최유력 방향을 비교용으로 남긴다", () => {
  const prediction = predictionForGame([
    option("홈", 2.3, 0.45), option("원정", 2.4, 0.42),
  ]);
  assert.equal(prediction.option["선택"], "홈");
  assert.equal(prediction.recommendation, "pass");
  assert.equal(predictionStrengthLabel(prediction), "패스");
});

test("기존 확률과 배당 조건을 통과해도 패스한다", () => {
  const prediction = predictionForGame([
    option("홈", 1.8, 0.58), option("원정", 2.1, 0.42),
  ]);
  assert.equal(prediction.option["선택"], "홈");
  assert.equal(prediction.recommendation, "pass");
  assert.equal(predictionStrengthLabel(prediction), "패스");
});

test("AI 반영만으로 추천하지 않는다", () => {
  const prediction = predictionForGame([
    option("홈", 1.5, 0.6), option("원정", 2.1, 0.4),
    { ...option("오버", 1.7, 0.65, "언더오버"), "AI반영": true },
  ]);
  assert.equal(prediction.option["선택"], "오버");
  assert.equal(prediction.recommendation, "pass");
  assert.equal(predictionStrengthLabel(prediction), "패스");
});

test("저배당 보조 선택도 패스한다", () => {
  const prediction = predictionForGame([
    { ...option("홈", 1.4, 0.72), "AI반영": true }, option("원정", 3.1, 0.28),
  ]);
  assert.equal(prediction.recommendation, "pass");
  assert.equal(predictionStrengthLabel(prediction), "패스");
});

test("생성기의 최종 예상 적중확률을 화면 확률로 사용한다", () => {
  const prediction = predictionForGame([
    { ...option("홈", 1.8, 0.54), predicted_hit_prob: 0.63 },
    option("원정", 2.1, 0.46),
  ]);
  assert.equal(prediction.option["선택"], "홈");
  assert.equal(prediction.probability, 0.63);
});

test("배당이 없거나 홀짝만 있으면 억지 픽을 만들지 않는다", () => {
  assert.equal(predictionForGame([]), null);
  assert.equal(predictionForGame([option("홀", 1.8, 0.5, "홀짝")]), null);
});
