/**
 * JavaScript Hoisting demonstration & runtime verification module.
 * Contrasts function declaration hoisting, `var` hoisting, function expressions,
 * and `let`/`const` Temporal Dead Zone (TDZ) semantics.
 */

export function evaluateHoistingRules() {
  // 1. Function declaration is hoisted with its body intact.
  const fnBeforeDecl = hoistedHelper('SENTRA')

  function hoistedHelper(prefix) {
    return `${prefix}:hoisted-fn`
  }

  // 2. `var` declaration is hoisted to function scope with initial value `undefined`.
  // Accessed via a closure before initialization so ESLint no-use-before-define stays clean.
  const readVarBeforeInit = () => hoistedVar
  const beforeAssign = readVarBeforeInit()
  var hoistedVar = 'assigned-after'
  const afterAssign = hoistedVar

  // 3. `let`/`const` remain in Temporal Dead Zone until their declaration executes.
  let tdzTriggered = false
  try {
    const readTdz = () => tdzConst
    readTdz()
    const tdzConst = 'initialized'
  } catch (err) {
    tdzTriggered = err instanceof ReferenceError
  }

  // 4. Function expression assigned to `const` is NOT callable before initialization.
  let fnExprTdz = false
  try {
    const callExpr = () => exprFn()
    callExpr()
    const exprFn = () => 'ok'
  } catch (err) {
    fnExprTdz = err instanceof ReferenceError
  }

  return {
    functionDeclarationHoisted: fnBeforeDecl === 'SENTRA:hoisted-fn',
    varBeforeAssignmentIsUndefined: beforeAssign === undefined,
    varAfterAssignmentValue: afterAssign,
    letConstTdzThrowsReferenceError: tdzTriggered,
    functionExpressionTdzThrowsReferenceError: fnExprTdz,
  }
}
