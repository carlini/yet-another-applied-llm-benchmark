from bench.dsl import *

DESCRIPTION = "Test if a model knows some latex macros explained poorly"

TAGS = ['explain']

question = "Latex format the word METHOD like Method but all caps with the other letters lower"

TestLatexLowerCaps = question >> LLMRun() >> SubstringEvaluator("textsc")
