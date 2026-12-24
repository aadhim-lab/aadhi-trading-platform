import { describe, expect, it } from "vitest";
import { invitationCode } from "@/lib/invitation";

const CODE = "inv1.ten_01.inv_01.aB-_9";

describe("the code in a pasted invitation", () => {
  it.each([
    ["the code", CODE],
    ["a line break inside", "inv1.ten_01.\r\n  inv_01.aB-_9\n"],
    ["quotes and brackets around it", `"<${CODE}>"`],
    ["zero-width and no-break spaces", `\u200b${CODE.slice(0, 9)}\u00a0${CODE.slice(9)}\ufeff`],
    ["the whole link", `https://quant.example/accept-invitation?token=${CODE}`],
    ["a link wrapped over two lines", `https://quant.example/accept-invi\ntation?token=inv1.ten_01.\ninv_01.aB-_9 `],
    ["a link with encoded spaces and more after it", `https://quant.example/accept-invitation?a=1&token=%20${CODE}%0A&b=2#x`],
  ])("reads %s", (_name, pasted) => expect(invitationCode(pasted)).toBe(CODE));

  it.each([["nothing", "  \n"], ["a link without a code", "https://quant.example/accept-invitation"], ["a link with an empty code", "https://quant.example/accept-invitation?token="]])(
    "finds none in %s",
    (_name, pasted) => expect(invitationCode(pasted)).toBe(""),
  );

  const FULL = `inv1.ten_01mam1n2gx.inv_01mam1n2gy.${"aB3-_".repeat(8)}xyz`;
  it.each([
    ["words after the link", `https://quant.example/accept-invitation?token=${FULL} See you there`],
    ["words before and after the code", `Hi Ravi, your code is ${FULL}\nSee you there!`],
    ["a line break inside and words after", `${FULL.slice(0, 50)}\n${FULL.slice(50)}\nThanks`],
    ["a full stop after it", `${FULL}.`],
    ["words that a link carried along", `https://quant.example/accept-invitation?token=${FULL}%20See%20you%20there`],
  ])("leaves out %s", (_name, pasted) => expect(invitationCode(pasted)).toBe(FULL));
});
