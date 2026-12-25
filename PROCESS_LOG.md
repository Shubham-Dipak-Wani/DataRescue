# Process Log: Shubham Wani

**Course:** CSCI 599 Agentic AI · **Assignment:** 4 (Capstone): DataRescue · **Team:** Individual

## 1. AI tools used

I used Claude to help with the design, code, tests, debugging, and documentation, including a sample structure for this log. I used ChatGPT to compare ideas and check the project against the assignment requirements. The agents inside DataRescue use NVIDIA NIM with nemotron-3-ultra-550b.

## 2. Development narrative

I considered Incident Commander and ReproLab before choosing DataRescue. I wanted something useful where I could actually check whether the agent's answer was correct. Keeping the Validator as plain code, separate from the AI agents, was an important decision. Once I started live runs, replies sometimes got cut off, and valid evidence was rejected because of formatting. An incorrect refund repair also passed every contract, which showed me that the checks needed more work.

## 3. AI-generated code attribution

Most of the code was generated with Claude. I chose the project, reviewed the code and outputs, ran the system, and asked for changes when something failed. I also requested the requirements audit. I did not copy or adapt code from tutorials, GitHub, Stack Overflow, or documentation examples.

## 4. Verification narrative

I checked the project using 98 offline tests, live evaluation runs, comparisons with hidden ground truth, and a Docker isolation check. The ChatGPT audit found 13 issues, including problems with approval handling and service permissions, which were addressed. I also checked whether repairs preserved data that was already correct. Across three full-system live runs, task success was 89%, and no incorrect change was applied.

## 5. What I learned

The biggest lesson was that passing all the checks does not always mean a fix is right. Claude helped me build faster, but I still had to run and question its work. Next time, I would start testing with the real model earlier instead of relying so much on offline tests.
