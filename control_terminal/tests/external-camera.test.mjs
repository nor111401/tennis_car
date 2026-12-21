import test from "node:test";
import assert from "node:assert/strict";
import { groundMatrix, projectGround } from "../src/external-camera.js";
test("trapezoid corners and center map to ground coordinates",()=>{
  const source=[[0,1],[1,1],[.75,0],[.25,0]], dest=[[0,0],[1,0],[1,1],[0,1]];
  const matrix=groundMatrix(source);
  [...source,[.5,1/3]].forEach((p,i)=>{
    const actual=projectGround(matrix,p), expected=dest[i]||[.5,.5];
    actual.forEach((v,k)=>assert.ok(Math.abs(v-expected[k])<1e-6));
  });
  assert.equal(projectGround(matrix,[.1,.1]),null);
});
test("reject crossed or duplicate corners",()=>{
  assert.throws(()=>groundMatrix([[0,1],[.75,0],[1,1],[.25,0]]));
  assert.throws(()=>groundMatrix([[0,1],[1,1],[1,1],[0,0]]));
});
